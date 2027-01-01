import React, { memo, useLayoutEffect, useRef } from 'react';
import { renderMarkdown } from '../markdown.js';
import { messageView } from '../view-models.js';
import { requestHref } from './customer-shared.js';
import { useConversation } from './useConversation';

const suggestions = [
  ['Track my order', 'Where is my order?'],
  ['Refund status', 'What is the status of my refunds?'],
  ['My support tickets', 'Show my support tickets'],
  ['Request a refund', 'Can I get a refund?'],
  ['Delivery fees', 'Why was I charged a delivery fee?'],
];

// This leaf exclusively owns Markdown's safe DOM output. No HTML injection or second parser.
const Markdown = memo(function Markdown({ value, className }) {
  const element = useRef(null);
  useLayoutEffect(() => {
    const root = element.current;
    if (root) root.replaceChildren(...renderMarkdown(root.ownerDocument, value).childNodes);
  }, [value]);
  return <div ref={element} className={className} />;
});
const Message = memo(function Message({ message }) {
  const v = messageView(message);
  return <article className={`message message--${v.role}`}>
    <header className="message__meta"><span className="message__author">{v.label}</span></header>
    {v.role !== 'assistant' ? <p className="message__body">{v.content}</p> : <>
      <Markdown value={v.content} className="md message__markdown" />
      {!!v.sources.length && <details className="message__sources" aria-label="Sources for this answer">
        <summary className="message__source-summary">Sources ({v.sources.length})</summary>
        <ul className="source-list">{v.sources.map((s, i) =>
          <li className="source-item" key={i}><p className="source-item__title">{[s.filename,s.heading].filter(Boolean).join(' · ') || 'Policy source'}</p>
            {s.content && <details className="source-item__details"><summary>View policy excerpt</summary>
              <Markdown value={s.content} className="md md--excerpt source-item__excerpt" /></details>}</li>)}</ul>
      </details>}
      {!!v.actions.length && <section className="message__actions" aria-label="Actions taken for this reply">
        <h4 className="message__subheading">Actions</h4><ul className="action-list">
        {v.actions.map((a, i) => <li key={i} className={`action-item action-item--${a.tone}`}>
          <div className="action-item__header"><span className="action-item__title">{a.title}</span>{' '}<span className="status-badge">{a.outcome}</span></div>
          {a.message && a.message.trim() !== v.content.trim() && <p className="action-item__message">{a.message}</p>}
          {!!a.facts.length && <p className="action-item__facts">{a.facts.join(' · ')}</p>}
          {a.requests.map(r => <a key={r.kind + r.id} href={requestHref(r.kind, r.id)}>Track {r.kind} #{r.id}</a>)}
        </li>)}</ul>
      </section>}
    </>}
  </article>;
});
function AuthPanel({ session: s }) {
  const p = s.panel;
  return <>
    <section id="auth-panel" className="auth-panel" aria-live="polite" hidden={!p}>
      <p id="auth-panel-title" className="auth-panel__title">{p?.title}</p>
      <p id="auth-panel-message" className="auth-panel__message">{p?.message}</p>
      <div className="auth-panel__actions">
        <a id="auth-panel-signin" className="button button--primary button--compact" href={p?.signIn || '/auth/login'} hidden={!p?.signIn}>Sign in</a>
        <button id="auth-panel-retry" className="button button--quiet button--compact" type="button" hidden={!p?.retry} onClick={s.check}>Try again</button>
      </div>
    </section>
    <div id="auth-error" className="feedback feedback--error" role="alert" hidden={!s.error}>{s.error}</div>
  </>;
}

const scrollEnd = el => Math.max(0, el.scrollHeight - el.clientHeight);

// Message cards are ordered vertically, so locating the visible card is logarithmic
// even with a long history.
function firstVisibleMessage(log, top) {
  const messages = log.children;
  let lo = 0, hi = messages.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (messages[mid].getBoundingClientRect().bottom <= top) lo = mid + 1;
    else hi = mid;
  }
  return messages[lo];
}

export default function CustomerChat({ api, session, refresh }) {
  const c = useConversation(api, session, refresh);
  const scroller = useRef(null);
  const log = useRef(null);
  const scroll = useRef({ end: 0, pinned: true });
  useLayoutEffect(() => {
    const el = c.input.current;
    if (el) { el.style.height = 'auto'; el.style.height = Math.min(Math.max(el.scrollHeight, 40), 144) + 'px'; }
  }, [c.input, c.draft]);
  useLayoutEffect(() => {
    const el = scroller.current;
    // Fonts, viewport changes, and composer sizing can alter the end after a message commit.
    // Use the previous scroll extent so native layout-induced scrolls cannot clear the pin.
    const remember = () => {
      const state = scroll.current;
      state.end = scrollEnd(el);
      state.pinned = state.end - el.scrollTop < 2;
      const top = el.getBoundingClientRect().top;
      state.anchor = state.pinned ? null : firstVisibleMessage(log.current, top);
      if (state.anchor) state.offset = state.anchor.getBoundingClientRect().top - top;
    };
    const reflow = () => {
      const state = scroll.current;
      if (state.pinned) {
        el.scrollTop = scrollEnd(el);
      } else if (state.anchor?.isConnected) {
        // Preserve the visible message, not an obsolete pixel offset after text wraps.
        const offset = state.anchor.getBoundingClientRect().top - el.getBoundingClientRect().top;
        el.scrollTop += offset - state.offset;
      }
      remember();
    };
    const onScroll = () => {
      if (scrollEnd(el) !== scroll.current.end) reflow();
      else remember();
    };
    const observer = new ResizeObserver(reflow);
    observer.observe(el);
    observer.observe(log.current);
    el.addEventListener('scroll', onScroll, { passive: true });
    return () => { observer.disconnect(); el.removeEventListener('scroll', onScroll); };
  }, []);
  useLayoutEffect(() => {
    const el = scroller.current;
    scroll.current = { end: scrollEnd(el), pinned: true };
    // A committed turn goes to the actual latest reply rather than a moving animation target.
    if (c.messages.length) el.scrollTop = scroll.current.end;
  }, [c.messages]);
  const status = session.loading ? 'Checking your session…' : c.status;
  return <section className="chat-workspace" aria-labelledby="chat-title">
    <div className="workspace-header"><h1 id="chat-title">Support chat</h1></div>
    <div className="chat-surface">
      <div ref={scroller} id="chat-content" className="chat-content">
        <AuthPanel session={session} />
        <div id="chat-load-error" className="feedback feedback--error" role="alert" hidden={!c.loadError}>
          <p id="chat-load-error-message">{c.loadError}</p><button id="chat-retry" className="button button--quiet" type="button" onClick={() => c.load(true)}>{c.retry}</button>
          {c.canDiscard && <button className="button button--quiet" type="button" onClick={c.discard}>Discard draft and continue</button>}
        </div>
        <div id="chat-empty" className="empty-state" hidden={!['ready', 'sending'].includes(c.phase) || !!c.messages.length}>
          <p className="empty-state__title">How can we help?</p><p className="muted">Ask about an order, refund, or delivery.</p>
        </div>
        <div ref={log} id="chat-log" className="chat-log" role="log" aria-live="polite" aria-label="Conversation" aria-relevant="additions text">
          {c.phase === 'loading' && <p className="placeholder">Loading conversation…</p>}
          {c.messages.map((m, i) => <Message key={m.id ?? `local-${i}`} message={m} />)}
        </div>
      </div>
      <div className="samples" aria-labelledby="samples-title"><h2 id="samples-title" className="sr-only">Suggested questions</h2>
        <div className="samples__list">{suggestions.map(([label, question]) => <button key={label}
          className="sample-button" type="button" data-sample-question={question} disabled={!c.enabled}
          onClick={() => { c.setDraft(question); c.input.current?.focus({preventScroll:true}); }}>{label}</button>)}</div>
      </div>
      <div className="composer-dock">
        <form id="chat-form" className="composer" noValidate aria-busy={!c.enabled}
          onSubmit={event => { event.preventDefault(); void c.send(c.draft); }}>
          <label className="sr-only" htmlFor="chat-input">Message</label>
          <textarea ref={c.input} id="chat-input" className="composer__input" name="message" rows={1} maxLength={4000}
            placeholder="Ask a question…" aria-describedby="chat-hint" value={c.draft} disabled={!c.enabled}
            onChange={event => c.setDraft(event.currentTarget.value)} onKeyDown={event => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) {
                event.preventDefault(); event.currentTarget.form?.requestSubmit();
              }
            }} />
          <button id="chat-send" className="composer__send" type="submit" aria-label="Send message"
            title="Send message" disabled={!c.enabled || !c.draft.trim()}><svg aria-hidden="true" width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d="M10 16V4m-5 5 5-5 5 5"/></svg></button>
        </form>
        <div className="composer__meta"><p id="chat-hint" className="hint">Enter to send · Shift+Enter for a new line</p>
          <p id="chat-status" className="status-line" role="status" aria-live="polite"
            data-active={(session.loading || c.phase === 'loading' || c.phase === 'sending') && status ? 'true' : undefined}>{status}</p>
        </div>
        <div id="chat-error" className="feedback feedback--error" role="alert" hidden={!c.error}>{c.error}</div>
      </div>
    </div>
  </section>;
}
