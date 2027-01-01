import { useCallback, useLayoutEffect, useRef, useState } from 'react';
import { ApiError } from '../api.js';
import { reconcileRecoveredHistory } from '../core.js';
import { authErrorCopy, sanitizeStatusMessage } from '../view-models.js';
const initial = { epoch: -1, phase: 'off', messages: [], status: '', error: '', loadError: '', retry: 'Try again', canDiscard: false };
function errorText(e) {
  if (e instanceof ApiError && e.retryAfter && !/\b\d+\s*second/i.test(e.message)) {
    return `${e.message} Try again in ${e.retryAfter} seconds.`;
  }
  return e instanceof Error && e.message ? e.message : 'Something went wrong. Please try again.';
}
const recoveryNotice = {
  uncertain: ['Could not confirm which reply belongs to your message.', 'Reload and review the conversation before sending again. Your draft is preserved.'],
  partial: ['Reply did not finish.', 'Your reply is incomplete. Reload the conversation before sending again.'],
  failed: ['Could not confirm whether your message was saved.', 'We couldn’t confirm your message was saved. Reload the conversation before sending again.'],
};

export function useConversation(api, session, refresh) {
  const { epoch, conversation, storageKey, clearDraft, expire } = session;
  const [state, setState] = useState(initial);
  const [draft, setDraft] = useState('');
  const scope = useRef(null);
  const pending = useRef(null);
  const revision = useRef(0);
  const busy = useRef(false);
  const input = useRef(null);
  const chat = state.epoch === epoch ? state : { ...initial, epoch };
  const update = (patch) => setState(s => ({ ...s, ...patch }));
  const focus = () => requestAnimationFrame(() => input.current?.focus());

  // The write may have succeeded even when both its stream and the first history read
  // failed. Keep the original baseline until an authenticated GET settles that exact turn.
  const recover = useCallback(async (attempt, run, manual = false) => {
    const current = () => run === revision.current && pending.current === attempt;
    const show = patch => setState({ ...initial, epoch, ...patch });
    const block = (kind, messages) => {
      const [status, loadError] = recoveryNotice[kind];
      show({ phase: 'blocked', messages, status, loadError, retry: 'Reload conversation',
        canDiscard: manual && kind !== 'failed' });
    };
    try {
      const fresh = await api.getHistory(attempt.conversation);
      if (!current()) return;
      let { status } = reconcileRecoveredHistory(fresh, attempt.before, attempt.message);
      // Once a changed history was observed, a later baseline-only snapshot isn't proof of no write.
      if (status === 'unchanged' && attempt.lastStatus) status = 'uncertain';
      attempt.latest = fresh;
      if (status === 'partial' || status === 'uncertain') {
        block(status, fresh);
        if (attempt.lastStatus !== status) refresh();
        attempt.lastStatus = status;
        return;
      }
      pending.current = null;
      if (status === 'committed') {
        show({ phase: 'ready', messages: fresh, status: 'Reply recovered from conversation history.' });
        setDraft(value => value.trim() === attempt.message ? '' : value);
        refresh();
      } else {
        show({ phase: 'ready', messages: fresh, status: 'Message not sent.',
          error: 'No new reply was saved. Your message is still in the box to try again.' });
        focus();
      }
    } catch (e) {
      if (!current()) return;
      if (e instanceof ApiError && e.status === 401) expire();
      else block('failed', attempt.latest);
    }
  }, [api, epoch, expire, refresh]);

  const load = useCallback(async (manual = false) => {
    const run = ++revision.current;
    busy.current = false;
    if (!conversation) { setState({ ...initial, epoch }); return; }
    const attempt = pending.current;
    if (attempt?.storageKey === storageKey && attempt?.conversation === conversation) {
      setState({ ...initial, epoch, phase: 'loading', messages: attempt.latest,
        status: 'Checking whether your message was saved…' });
      return recover(attempt, run, manual);
    }
    setState({ ...initial, epoch, phase: 'loading', status: 'Loading conversation…' });
    try {
      const messages = await api.getHistory(conversation);
      if (run === revision.current) setState({ ...initial, epoch, messages, phase: 'ready' });
    } catch (e) {
      if (run !== revision.current) return;
      if (e instanceof ApiError && e.status === 401) { expire(); return; }
      setState({ ...initial, epoch, phase: 'blocked',
        loadError: e instanceof ApiError && e.status === 403 ? authErrorCopy(e) : errorText(e) });
    }
  }, [api, conversation, storageKey, epoch, expire, recover]);

  useLayoutEffect(() => {
    // Retain drafts after an expired session only for the same identity.
    if (clearDraft || (storageKey && storageKey !== scope.current)) { setDraft(''); pending.current = null; }
    if (storageKey || clearDraft) scope.current = storageKey;
    void load();
    return () => { revision.current++; };
  }, [load, clearDraft, storageKey]);

  const send = async (value) => {
    if (!conversation || chat.phase !== 'ready' || busy.current) return;
    const message = value.trim();
    if (!message) { update({ error: 'Type a message before sending.' }); focus(); return; }
    const run = ++revision.current;
    const current = () => revision.current === run;
    const saved = () => setDraft(d => d.trim() === message ? '' : d);
    busy.current = true;
    update({ phase: 'sending', error: '', loadError: '', status: 'Sending your message…' });
    try {
      const result = await api.streamChat(conversation, message, {
        onStatus: (s) => { if (current()) update({ status: sanitizeStatusMessage(s) }); },
      });
      if (!current()) return;
      update({ phase: 'ready', status: 'Reply received.', messages: [...chat.messages, { role: 'user', content: message },
        { role: 'assistant', content: result.reply, meta_json: { sources: result.sources, actions: result.actions } }] });
      saved();
      if (result.actions.some((action) => action.result.ok || action.result.data?.handoff)) refresh();
    } catch (e) {
      if (!current()) return;
      if (e instanceof ApiError && e.status === 401) { expire(); return; }
      if (!(e instanceof ApiError && e.ambiguous) || e.status === 403) {
        update({ phase: 'ready', status: 'Message not sent.',
          error: e instanceof ApiError && e.status === 403 ? authErrorCopy(e) : errorText(e) });
        focus(); return;
      }
      // A lost stream may already have committed an action. Read history once; never replay a POST.
      update({ status: 'Checking whether your message was saved…' });
      const attempt = { storageKey, conversation, before: chat.messages, latest: chat.messages, message };
      pending.current = attempt;
      await recover(attempt, run);
    } finally {
      if (current()) busy.current = false;
    }
  };
  const discard = () => {
    const attempt = pending.current;
    if (!chat.canDiscard || !attempt || attempt.storageKey !== storageKey || attempt.conversation !== conversation) return;
    if (!window.confirm('Discard this draft? Saved messages stay. Check your orders or requests before repeating an action.')) return;
    pending.current = null;
    setDraft('');
    setState({ ...initial, epoch, phase: 'ready', messages: attempt.latest, status: 'Draft discarded.' });
    focus();
  };
  return { ...chat, draft, setDraft, input, send, load, discard, enabled: chat.phase === 'ready' };
}
