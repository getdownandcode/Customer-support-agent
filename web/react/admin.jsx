import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { createApi } from '../api.js';
import { accountDisplayName, authErrorCopy } from '../view-models.js';
import { StaffWorkspace } from './admin-lists.jsx';

const api = createApi((...args) => window.fetch(...args));
const standard = 'Sign in with a staff account to review refunds and open tickets.';
const signedOut = { title: 'Sign in required', message: standard, login: true };
const expired = { title: 'Your session has expired', message: 'Your session has expired. Sign in with a staff account to continue.', login: true, retry: true };
const forbidden = { title: 'Staff access required', message: 'Only support staff can use this page.', home: true };
const unavailable = { title: 'Sign-in is unavailable', message: 'Account sign-in is not available right now. Please try again later.', retry: true };

export function AdminHeader({ onRefresh, disabled = true }) {
  return <div className="admin-header"><div className="workspace-header"><h1>Support admin</h1>
    <p className="lead">Review refunds and manage support tickets.</p>
  </div><button id="refresh-lists" type="button" className="button button--quiet" disabled={disabled} onClick={onRefresh}>Refresh lists</button></div>;
}

function AuthPanel({ panel, onRetry }) {
  return <section id="auth-panel" className="auth-panel" aria-live="polite" hidden={!panel}>
    <p id="auth-panel-title" className="auth-panel__title">{panel?.title}</p>
    <p id="auth-panel-message" className="auth-panel__message">{panel?.message}</p>
    <div className="auth-panel__actions">
      <a id="auth-panel-signin" className="button button--primary button--compact" href="/auth/login" hidden={!panel?.login}>Sign in</a>
      <a id="auth-panel-home" className="button button--quiet button--compact" href="index.html" hidden={!panel?.home}>Back to support chat</a>
      <button id="auth-panel-retry" type="button" className="button button--quiet button--compact" hidden={!panel?.retry} onClick={onRetry}>Try again</button>
    </div></section>;
}

function AdminApp() {
  const [view, setView] = useState({});
  const [logoutBusy, setLogoutBusy] = useState(false);
  const [authError, setAuthError] = useState('');
  const epoch = useRef(0), loggingOut = useRef(false);
  const { auth, panel } = view;
  function change(next) {
    epoch.current++;
    setView(next); setAuthError(''); loggingOut.current = false; setLogoutBusy(false);
  }
  function invalidate(error) {
    if (error?.status === 401) { api.clearAuth(); change({panel:expired}); return true; }
    if (error?.status === 403 && !/csrf/i.test(error.message || '')) {
      change({auth, panel:{...forbidden, message:authErrorCopy(error), retry:true}}); return true;
    }
    return false;
  }
  async function bootstrap() {
    api.clearAuth(); change({}); const ticket = epoch.current;
    try {
      const me = await api.getMe(); if (ticket !== epoch.current) return;
      if (!me.authenticated) change({panel:me.auth_configured ? signedOut : unavailable});
      else change({auth:me, panel:me.role === 'staff' ? null : forbidden});
    } catch (e) {
      if (ticket === epoch.current) change({panel:e.status === 401 ? expired :
        {...unavailable, title:e.status === 503 ? unavailable.title : 'Could not check your session', message:authErrorCopy(e)}});
    }
  }
  useEffect(() => { void bootstrap(); return () => { epoch.current++; api.clearAuth(); }; }, []);
  async function logout() {
    if (!auth || auth.local_demo || loggingOut.current) return;
    const ticket = epoch.current; loggingOut.current = true; setLogoutBusy(true); setAuthError('');
    try {
      const result = await api.logout(); if (ticket !== epoch.current) return;
      if (result.ok) { api.clearAuth(); change({panel:{...signedOut, title:'You have signed out'}}); }
      else setAuthError('Could not sign out. Please try again.');
    } catch (e) {
      if (ticket === epoch.current && !invalidate(e)) setAuthError(authErrorCopy(e, {context:'logout'}));
    } finally { if (ticket === epoch.current) { loggingOut.current = false; setLogoutBusy(false); } }
  }
  const generation = epoch.current;
  return <><a className="skip-link" href="#main">Skip to content</a>
    <header className="site-header"><div className="site-header__inner">
      <div className="brand"><span className="brand__mark" aria-hidden="true">QB</span><div><p className="brand__name">QuickBite</p><p className="brand__scope">Admin review</p></div></div>
      <nav className="site-nav" aria-label="Primary">
        <span id="demo-chip" className="demo-chip" hidden={!auth?.local_demo}>Local demo</span>
        <span id="account-name" className="account-name" hidden={!auth}>{accountDisplayName(auth)}</span>
        <a className="nav-link" href="index.html">Support chat</a>
        <a id="sign-in-link" href="/auth/login" className="button button--primary button--compact" hidden={!panel?.login}>Sign in</a>
        <button id="sign-out-button" type="button" className="button button--quiet button--compact" hidden={!auth || auth.local_demo} disabled={logoutBusy} onClick={logout}>{logoutBusy ? 'Signing out…' : 'Sign out'}</button>
      </nav></div></header>
    <main id="main" className="admin-workspace">
      {(!auth || panel) && <AdminHeader/>}
      <AuthPanel panel={panel} onRetry={bootstrap}/>
      <div id="auth-error" className="feedback feedback--error" role="alert" hidden={!authError}>{authError}</div>
      {auth?.role === 'staff' && !panel && <StaffWorkspace key={generation} api={api} current={() => generation === epoch.current} invalidate={invalidate} Header={AdminHeader}/>}
    </main><footer className="site-footer"><p id="site-footer-text">{auth?.local_demo ? 'Local demo — decisions update the shared demo database.' : 'QuickBite admin review.'}</p></footer></>;
}

createRoot(document.getElementById('root')).render(<AdminApp/>);
