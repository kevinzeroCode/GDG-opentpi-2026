import { auth } from '../firebase';

// 取得目前登入者的 Firebase ID token；未登入回傳 null。
// SDK 會快取 token 並在過期前（約 1 小時）自動更新，呼叫端不要自行保存。
export const getAuthToken = async () => {
  const user = auth.currentUser;
  return user ? user.getIdToken() : null;
};
