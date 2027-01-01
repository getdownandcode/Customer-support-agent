import { accountDisplayName } from '../../view-models.js';

const DEFAULT_LOGIN_URL = '/auth/login';

function setHidden(el, hidden) {
  if (el) el.hidden = hidden;
}

function setText(el, text) {
  if (el) el.textContent = text;
}

function setHref(el, href) {
  if (el) el.setAttribute('href', href);
}

export function createAuthUi(doc, { footerDemoText, footerDefaultText } = {}) {
  const demoChip = doc.getElementById('demo-chip');
  const accountName = doc.getElementById('account-name');
  const adminLink = doc.getElementById('admin-link');
  const signInLink = doc.getElementById('sign-in-link');
  const signOutButton = doc.getElementById('sign-out-button');
  const footerText = doc.getElementById('site-footer-text');

  const panel = doc.getElementById('auth-panel');
  const panelTitle = doc.getElementById('auth-panel-title');
  const panelMessage = doc.getElementById('auth-panel-message');
  const panelSignIn = doc.getElementById('auth-panel-signin');
  const panelHome = doc.getElementById('auth-panel-home');
  const panelRetry = doc.getElementById('auth-panel-retry');
  const authError = doc.getElementById('auth-error');

  const clearError = () => {
    setText(authError, '');
    setHidden(authError, true);
  };

  const showError = (message) => {
    setText(authError, message);
    setHidden(authError, false);
  };

  const setFooter = (localDemo) => {
    if (!footerText) return;
    footerText.textContent = localDemo ? footerDemoText : footerDefaultText;
  };

  const hidePanel = () => {
    setHidden(panel, true);
    setText(panelTitle, '');
    setText(panelMessage, '');
    setHidden(panelSignIn, true);
    setHidden(panelHome, true);
    setHidden(panelRetry, true);
  };

  const showPanel = ({
    title,
    message,
    showSignIn = false,
    loginUrl = DEFAULT_LOGIN_URL,
    showHome = false,
    showRetry = false,
    retryLabel = 'Try again',
  }) => {
    setText(panelTitle, title);
    setText(panelMessage, message);
    setHref(panelSignIn, loginUrl);
    setHidden(panelSignIn, !showSignIn);
    setHidden(panelHome, !showHome);
    if (panelRetry) {
      panelRetry.textContent = retryLabel;
      panelRetry.hidden = !showRetry;
      panelRetry.disabled = false;
    }
    setHidden(panel, false);
  };

  return {
    signOutButton,
    retryButton: panelRetry,
    clearError,
    showError,

    setSignOutBusy(busy) {
      if (!signOutButton) return;
      signOutButton.disabled = busy;
      signOutButton.textContent = busy ? 'Signing out…' : 'Sign out';
    },

    renderLoading() {
      clearError();
      setHidden(demoChip, true);
      setHidden(accountName, true);
      setText(accountName, '');
      setHidden(adminLink, true);
      setHidden(signInLink, true);
      setHidden(signOutButton, true);
      setFooter(false);
      hidePanel();
    },

    renderAuthenticated(auth) {
      clearError();
      hidePanel();
      setHidden(demoChip, !auth.local_demo);
      setText(accountName, accountDisplayName(auth));
      setHidden(accountName, false);
      setHidden(adminLink, auth.role !== 'staff');
      setHidden(signInLink, true);
      setHidden(signOutButton, auth.local_demo);
      if (signOutButton) {
        signOutButton.disabled = false;
        signOutButton.textContent = 'Sign out';
      }
      setFooter(auth.local_demo);
    },

    renderSignedOut({
      title = 'Sign in to continue',
      message,
      loginUrl = DEFAULT_LOGIN_URL,
      showRetry = false,
    } = {}) {
      clearError();
      setHidden(demoChip, true);
      setHidden(accountName, true);
      setText(accountName, '');
      setHidden(adminLink, true);
      setHref(signInLink, loginUrl);
      setHidden(signInLink, false);
      setHidden(signOutButton, true);
      setFooter(false);
      showPanel({
        title,
        message,
        showSignIn: true,
        loginUrl,
        showHome: false,
        showRetry,
      });
    },

    renderUnavailable({ title, message, showRetry = true, showSignIn = false, loginUrl = DEFAULT_LOGIN_URL } = {}) {
      clearError();
      setHidden(demoChip, true);
      setHidden(accountName, true);
      setText(accountName, '');
      setHidden(adminLink, true);
      if (showSignIn) {
        setHref(signInLink, loginUrl);
        setHidden(signInLink, false);
      } else {
        setHidden(signInLink, true);
      }
      setHidden(signOutButton, true);
      setFooter(false);
      showPanel({
        title,
        message,
        showSignIn,
        loginUrl,
        showHome: false,
        showRetry,
      });
    },

    renderForbidden({
      auth = null,
      title = 'Staff access required',
      message,
      showHome = true,
      showSignIn = false,
      loginUrl = DEFAULT_LOGIN_URL,
      showRetry = false,
    } = {}) {
      clearError();
      if (auth && auth.authenticated) {
        setHidden(demoChip, !auth.local_demo);
        setText(accountName, accountDisplayName(auth));
        setHidden(accountName, false);
        setHidden(adminLink, true);
        setHidden(signInLink, true);
        setHidden(signOutButton, auth.local_demo);
        setFooter(auth.local_demo);
      } else {
        setHidden(demoChip, true);
        setHidden(accountName, true);
        setText(accountName, '');
        setHidden(adminLink, true);
        setHidden(signInLink, !showSignIn);
        if (showSignIn) setHref(signInLink, loginUrl);
        setHidden(signOutButton, true);
        setFooter(false);
      }
      showPanel({
        title,
        message,
        showSignIn,
        loginUrl,
        showHome,
        showRetry,
      });
    },
  };
}
