import React, { useCallback, useLayoutEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { createApi } from '../api.js';
import { accountDisplayName } from '../view-models.js';
import CustomerChat from './CustomerChat';
import CustomerPanels from './CustomerPanels';
import OrdersContent from './OrdersContent';
import { useCustomerSession } from './useCustomerSession';

export function CustomerWorkspace({ api }) {
  const session = useCustomerSession(api);
  const { auth, panel } = session;
  const [ordersOpen, setOrdersOpen] = useState(false);
  const [updatesOpen, setUpdatesOpen] = useState(false);
  const [unread, setUnreadCount] = useState(0);
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = useCallback(() => setRefreshKey(k => k + 1), []);
  const headerRef = useRef(null);
  useLayoutEffect(() => {
    // Account actions wrap with font zoom; measure the header instead of subtracting a guessed height.
    const header = headerRef.current;
    const measure = () => header.parentElement.style.setProperty('--header-height', header.offsetHeight + 'px');
    measure();
    const observer = new ResizeObserver(measure); observer.observe(header);
    return () => observer.disconnect();
  }, []);
  const toggleRef = useRef(null);
  const closeRef = useRef(null);
  const closeOrders = () => { toggleRef.current?.focus(); setOrdersOpen(false); };
  useLayoutEffect(() => { if (ordersOpen) closeRef.current?.focus({ preventScroll: true }); }, [ordersOpen]);
  useLayoutEffect(() => { setUpdatesOpen(false); setUnreadCount(0); }, [session.epoch]);
  const shared = { api, auth, epoch: session.epoch, refreshKey, onExpired: session.expire };
  return <>
    <div id="support-workspace">
      <a className="skip-link" href="#main">Skip to content</a>
      <header ref={headerRef} className="site-header"><div className="site-header__inner">
        <div className="brand"><span className="brand__mark" aria-hidden="true">QB</span>
          <div><p className="brand__name">QuickBite</p><p className="brand__scope">Order support</p></div>
          <span id="demo-chip" className="demo-chip" hidden={!auth?.local_demo}>Local demo</span>
          <span id="account-name" className="account-name" hidden={!auth || auth.local_demo}>{accountDisplayName(auth)}</span>
        </div>
        <nav className="site-nav" aria-label="Primary">
          <button ref={toggleRef} id="orders-toggle" className="button button--quiet orders-toggle"
            type="button" aria-controls="orders-drawer" aria-expanded={ordersOpen}
            onClick={() => ordersOpen ? closeOrders() : setOrdersOpen(true)}>
            <svg aria-hidden="true" viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><rect x="2.5" y="3.5" width="15" height="13" rx="2"/><path d="M12 3.5v13M14.5 7h.5M14.5 10h.5"/></svg>
            <span>Orders</span>
          </button>
          <button id="notifications-toggle" className="button button--quiet button--compact" type="button"
            aria-controls="notifications" aria-expanded={updatesOpen} aria-label={`Updates, ${unread} unread`}
            hidden={!auth?.customer} onClick={() => setUpdatesOpen(open => !open)}>
            Updates <span id="notifications-badge" className="notification-count" hidden={!unread}>{unread}</span>
          </button>
          <a id="admin-link" className="nav-link" href="admin.html" hidden={auth?.role !== 'staff'}>Admin</a>
          <a id="sign-in-link" className="button button--primary button--compact" href={panel?.signIn || '/auth/login'} hidden={!panel?.signIn}>Sign in</a>
          <button id="sign-out-button" className="button button--quiet button--compact" type="button" hidden={!auth || auth.local_demo}
            disabled={session.signingOut} onClick={session.logout}>{session.signingOut ? 'Signing out…' : 'Sign out'}</button>
        </nav>
      </div></header>
      <main id="main" className="workspace">
        <div id="support-main" className="support-main" data-orders-open={String(ordersOpen)}>
          <div id="orders-drawer" className="orders-drawer" inert={!ordersOpen} aria-hidden={!ordersOpen}
            onKeyDown={event => { if (event.key === 'Escape' && !event.defaultPrevented) { event.preventDefault(); closeOrders(); } }}>
            <OrdersContent {...shared} closeRef={closeRef} onClose={closeOrders} placeholder={session.ordersPlaceholder} refresh={refresh} />
          </div>
          <CustomerChat api={api} session={session} refresh={refresh} />
        </div>
        <CustomerPanels {...shared} updatesOpen={updatesOpen} setUpdatesOpen={setUpdatesOpen}
          setUnreadCount={setUnreadCount} clearDraft={session.clearDraft} />
      </main>
      <footer className="site-footer"><p id="site-footer-text">{auth?.local_demo ?
        'Local demo — demo customer only, no sign-in required.' : 'QuickBite order support.'}</p></footer>
    </div>
    <div id="refund-dialog-root" className="refund-overlay" hidden />
  </>;
}

const mount = document.getElementById('root');
if (mount) createRoot(mount).render(<CustomerWorkspace api={createApi((...args) => window.fetch(...args))} />);
