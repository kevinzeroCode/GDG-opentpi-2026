import { auth } from '../firebase';
import { getAuthToken } from './authToken';

const ANON_KEY = 'quant_watchlist';
const API_BASE = () => import.meta.env.VITE_API_BASE_URL || '';

// ── 取得目前使用者的 localStorage key ───────────────────────────
// 登入時依 Firebase uid 分開存放；shares / avgCost 只存在本地（後端沒有這些欄位）
const storageKey = () => {
  const uid = auth.currentUser?.uid;
  return uid ? `quant_watchlist_u${uid}` : ANON_KEY;
};

const authHeaders = async () => {
  const h = { 'Content-Type': 'application/json' };
  const token = await getAuthToken();
  if (token) h['Authorization'] = `Bearer ${token}`;
  return h;
};

// ── 格式遷移 ─────────────────────────────────────────────────────
const migrate = (raw) => {
  if (!Array.isArray(raw)) return [];
  return raw.map((item) =>
    typeof item === 'string' ? { ticker: item, shares: 0, avgCost: 0 } : { avgCost: 0, ...item }
  );
};

// ── 後端同步（僅登入時；失敗不影響本地操作）──────────────────────
const syncToPlatform = async (method, path, body) => {
  if (!auth.currentUser) return;
  try {
    const res = await fetch(`${API_BASE()}/api/watchlist${path}`, {
      method,
      headers: await authHeaders(),
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
    if (!res.ok) console.warn(`watchlist ${method} failed: ${res.status}`);
  } catch (e) {
    console.warn(`watchlist ${method} failed:`, e);
  }
};

const syncAdd = (ticker) => syncToPlatform('POST', '', { ticker });
const syncRemove = (ticker) => syncToPlatform('DELETE', `/${encodeURIComponent(ticker)}`);

const saveLocal = (list) => localStorage.setItem(storageKey(), JSON.stringify(list));

// ── 本地 localStorage 操作 ────────────────────────────────────────
export const getWatchlist = () => {
  try {
    const raw = JSON.parse(localStorage.getItem(storageKey())) || [];
    return migrate(raw);
  } catch {
    return [];
  }
};

export const addToWatchlist = (ticker) => {
  if (!ticker) return;
  const list = getWatchlist();
  if (!list.some((item) => item.ticker === ticker)) {
    list.push({ ticker, shares: 0, avgCost: 0 });
    saveLocal(list);
    syncAdd(ticker);
  }
};

export const removeFromWatchlist = (ticker) => {
  const list = getWatchlist().filter((item) => item.ticker !== ticker);
  saveLocal(list);
  syncRemove(ticker);
};

export const isInWatchlist = (ticker) =>
  getWatchlist().some((item) => item.ticker === ticker);

export const updateShares = (ticker, shares) => {
  const list = getWatchlist();
  const item = list.find((i) => i.ticker === ticker);
  if (item) {
    item.shares = Number(shares) || 0;
    saveLocal(list);
  }
};

export const updateAvgCost = (ticker, avgCost) => {
  const list = getWatchlist();
  const item = list.find((i) => i.ticker === ticker);
  if (item) {
    item.avgCost = Number(avgCost) || 0;
    saveLocal(list);
  }
};

// ── 從後端載入個人自選股 ─────────────────────────────────────────
// 登入後呼叫。後端是清單的來源：本地清單改成與後端一致，
// 但保留本地已有的 shares / avgCost。未登入或後端不可用時不動本地資料。
// 回傳是否有更新本地資料。
export const syncWatchlistFromPlatform = async () => {
  const uid = auth.currentUser?.uid;
  if (!uid) return false;
  try {
    const res = await fetch(`${API_BASE()}/api/watchlist`, { headers: await authHeaders() });
    if (!res.ok) {
      console.warn(`watchlist GET failed: ${res.status}`);
      return false;
    }
    const data = await res.json();
    const remoteTickers = (data.items || []).map((i) => i.ticker);
    if (auth.currentUser?.uid !== uid) return false; // 請求期間已切換帳號

    const localByTicker = new Map(getWatchlist().map((i) => [i.ticker, i]));
    const next = remoteTickers.map(
      (t) => localByTicker.get(t) || { ticker: t, shares: 0, avgCost: 0 }
    );
    saveLocal(next);
    return true;
  } catch (e) {
    console.warn('watchlist GET failed:', e);
    return false;
  }
};
