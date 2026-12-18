// Firebase public Web SDK; only loaded if Firebase Google login is configured.
// Use in-memory persistence: after the server creates its own HTTP-only session,
// release the Firebase client session and do not retain provider tokens locally.
import { initializeApp } from "https://www.gstatic.com/firebasejs/13.5.1/firebase-app.js";
import { initializeAuth, inMemoryPersistence, browserPopupRedirectResolver,
  GoogleAuthProvider, signInWithPopup, signOut } from "https://www.gstatic.com/firebasejs/13.5.1/firebase-auth.js";

export function createGoogleClient(config) {
  const app=initializeApp(config,"sparebridge-google");
  const auth=initializeAuth(app,{
    persistence:inMemoryPersistence,
    popupRedirectResolver:browserPopupRedirectResolver
  });
  const provider=new GoogleAuthProvider();
  provider.setCustomParameters({prompt:"select_account"});
  return {
    // Invoke immediately from a user click to preserve popup activation.
    async authenticate(exchange) {
      const result=await signInWithPopup(auth,provider);
      try {
        const token=await result.user.getIdToken();
        return await exchange(token);
      } finally {
        // Firebase sign-out only clears the SDK session, not the user's Google account.
        try { await signOut(auth); } catch (_) {}
      }
    }
  };
}
