import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError } from '../api.js';
import { clearConversationId, conversationStorageKey, getOrCreateConversationId } from '../core.js';
import { authErrorCopy } from '../view-models.js';

function storage() {
  try { return window.localStorage; } catch { return null; }
}

const blank = {
  epoch: 0, auth: null, conversation: null, storageKey: null, panel: null,
  loading: true, ordersPlaceholder: '', clearDraft: false,
};
const signin = 'Sign in to see your orders.';
const unavailable = 'Orders are unavailable right now.';

export function useCustomerSession(api) {
  const [session, setSession] = useState(blank);
  const [error, setError] = useState('');
  const [signingOut, setSigningOut] = useState(false);
  const generation = useRef(0);
  const logoutIn = useRef(null);
  const conversationScope = useRef(null);
  const begin = useCallback(() => {
    ++generation.current;
    logoutIn.current = null;
    setSigningOut(false);
    setError('');
    return generation.current;
  }, []);
  const signedOut = useCallback((epoch, panel, ordersPlaceholder = signin, clearDraft = false) => {
    if (clearDraft) conversationScope.current = null;
    setSession({ ...blank, epoch, loading: false, panel, ordersPlaceholder, clearDraft });
  }, []);
  const check = useCallback(async () => {
    const epoch = begin();
    setSession({ ...blank, epoch });
    try {
      const me = await api.getMe();
      if (epoch !== generation.current) return;
      if (!me.authenticated) {
        if (me.auth_configured) signedOut(epoch, { title: 'Sign in to QuickBite Support',
          message: 'Sign in to view your orders and chat with support.', signIn: me.login_url });
        else signedOut(epoch, { title: 'Sign-in is unavailable',
          message: 'Account sign-in is not available right now. Please try again later.', retry: true }, unavailable);
        return;
      }
      const storageKey = conversationStorageKey(me);
      // The same in-page account retains its conversation even when localStorage
      // is unavailable. Otherwise session renewal could orphan an in-flight turn.
      const conversation = conversationScope.current?.storageKey === storageKey ?
        conversationScope.current.conversation : getOrCreateConversationId(storage(), undefined, storageKey);
      conversationScope.current = { storageKey, conversation };
      setSession({ ...blank, epoch, auth: me, storageKey, loading: false, conversation });
    } catch (e) {
      if (epoch !== generation.current) return;
      const status = e instanceof ApiError ? e.status : 0;
      signedOut(epoch, { title: status === 401 ? 'Your session has expired' : status === 503 ?
        'Sign-in is unavailable' : 'Could not check your session', message: authErrorCopy(e), retry: true,
        signIn: status === 401 ? '/auth/login' : undefined }, status === 401 ? signin : unavailable);
    }
  }, [api, begin, signedOut]);
  useEffect(() => { void check(); return () => { generation.current++; }; }, [check]);

  const expire = useCallback(() => {
    if (generation.current !== session.epoch) return;
    api.clearAuth();
    signedOut(begin(), { title: 'Your session has expired',
      message: 'Your session has expired. Sign in again to continue. Any unsent draft is still in the box.',
      signIn: '/auth/login', retry: true });
  }, [api, begin, session.epoch, signedOut]);

  const logout = async () => {
    const { auth, epoch, storageKey } = session;
    if (!auth || auth.local_demo || generation.current !== epoch || logoutIn.current === epoch) return;
    logoutIn.current = epoch; setSigningOut(true); setError('');
    try {
      const result = await api.logout();
      if (epoch !== generation.current) return;
      if (!result.ok) { setError('Could not sign out. Please try again.'); return; }
      clearConversationId(storage(), storageKey);
      signedOut(begin(), { title: 'You have signed out',
        message: 'Sign in again whenever you need help with an order.', signIn: '/auth/login' }, signin, true);
    } catch (e) {
      if (epoch !== generation.current) return;
      if (e instanceof ApiError && e.status === 401) {
        clearConversationId(storage(), storageKey);
        signedOut(begin(), { title: 'Your session has ended',
          message: 'Your session has already expired. Sign in again to continue.', signIn: '/auth/login' }, signin, true);
      } else setError(authErrorCopy(e, { context: 'logout' }));
    } finally {
      if (generation.current === epoch) { logoutIn.current = null; setSigningOut(false); }
    }
  };
  return { ...session, error, signingOut, check, expire, logout };
}
