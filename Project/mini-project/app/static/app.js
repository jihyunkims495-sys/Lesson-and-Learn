const el = (id) => document.getElementById(id);
let currentState = null;
let audioURL = null;
function newThread() {
  el('thread-id').value = `mail-${crypto.randomUUID().slice(0, 12)}`;
  sessionStorage.setItem('voice-desk-thread', el('thread-id').value);
  currentState = null;
  el('result').hidden = true;
  el('empty-state').hidden = false;
  el('history-detail').hidden = true;
  text('result-badge', 'READY');
  el('result-badge').classList.remove('complete');
  status('새 실행 ID를 만들었습니다. 음성 메모를 선택해 주세요.');
}
el('thread-id').value = sessionStorage.getItem('voice-desk-thread') || '';
if (!el('thread-id').value) newThread();
el('new-thread').addEventListener('click', newThread);
el('thread-id').addEventListener('change', () => sessionStorage.setItem('voice-desk-thread', el('thread-id').value));
function status(message, kind = '') {
  el('status').textContent = message;
  el('status').className = kind;
}
function busy(active) {
  for (const id of ['process-button', 'history-button', 'new-thread', 'thread-id', 'audio-file']) el(id).disabled = active;
  el('mail-form').setAttribute('aria-busy', String(active));
  el('process-button').firstChild.textContent = active ? '분석·검수 중… ' : '메일 만들기 ';
}
async function api(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : '입력값을 확인해 주세요.');
  }
  return data;
}
function text(id, value) { el(id).textContent = value ?? ''; }
function listItem(value) { const item = document.createElement('li'); item.textContent = value; return item; }
function reviewCard(review) {
  const card = document.createElement('li');
  card.className = 'review-card';
  const decision = review.decision || (review.score >= 4 ? 'pass' : review.iteration >= 2 ? 'limit' : 'refine');
  card.dataset.decision = decision;
  const heading = document.createElement('div');
  heading.className = 'review-heading';
  const phase = document.createElement('strong');
  phase.textContent = review.iteration === 0 ? '최초 초안' : `${review.iteration}차 보완 초안`;
  const score = document.createElement('span');
  score.className = 'review-score';
  score.textContent = `${review.score} / 5점`;
  heading.append(phase, score);
  card.appendChild(heading);
  if (review.subject !== undefined && review.body !== undefined) {
    const subject = document.createElement('h4');
    subject.textContent = review.subject;
    const body = document.createElement('p');
    body.className = 'review-body';
    body.textContent = review.body;
    card.append(subject, body);
  } else {
    const note = document.createElement('p');
    note.className = 'field-note';
    note.textContent = '이전 실행의 초안은 표시할 수 없습니다. 새 실행에서 수정 전후를 확인해 주세요.';
    card.appendChild(note);
  }
  const feedbackLabel = document.createElement('strong');
  feedbackLabel.className = 'feedback-label';
  feedbackLabel.textContent = '검수 피드백';
  const feedback = document.createElement('ul');
  feedback.className = 'review-feedback';
  feedback.append(...(review.feedback.length ? review.feedback : ['기준을 충족했습니다.']).map(listItem));
  const route = document.createElement('p');
  route.className = 'review-route';
  route.textContent = decision === 'pass' ? '기준 통과 → 콘솔 발송' : decision === 'limit' ? '보완 2회 한도 도달 → 콘솔 발송 (기준 미달)' : '기준 미달 → 피드백을 반영해 초안 보완 → 다시 검수';
  card.append(feedbackLabel, feedback, route);
  return card;
}
function render(state) {
  currentState = state;
  el('empty-state').hidden = true;
  el('result').hidden = false;
  const labels = { simulated_sent: '콘솔 발송 완료', simulated_sent_at_limit: '보완 한도 도달 · 콘솔 발송 완료', failed: '처리 실패', processing: '처리 중', draft: '초안 생성됨' };
  text('result-badge', state.sent ? 'COMPLETE' : state.delivery_status === 'failed' ? 'FAILED' : 'DRAFT');
  el('result-badge').classList.toggle('complete', Boolean(state.sent));
  text('quality', `${state.quality_score || 0} / 5`);
  text('iterations', `${state.iteration_count || 0} / 2`);
  text('deadline', state.deadline || '명시되지 않음');
  text('recipient', state.recipient_name ? `${state.recipient_name} <${state.recipient_email || '주소 확인 전'}>` : '분석 전');
  text('subject', state.subject || '아직 생성된 메일이 없습니다.');
  text('body', state.body);
  text('delivery-status', labels[state.delivery_status] || '처리 상태 확인 중');
  text('transcript', state.transcript);
  text('input-mode', state.input_mode === 'prepared_draft' ? '준비된 초안으로 자가 수정 과정을 확인하는 예제입니다.' : '입력 방식: 음성 파일 직접 분석');
  text('source-label', state.input_mode === 'prepared_draft' ? '예제 요청 원문' : '음성 전사 원문');
  const reviews = state.review_history || [];
  text('review-count', `검수 ${reviews.length}회 · 보완 ${state.iteration_count || 0}회`);
  const scorePath = reviews.map((review) => `${review.score}점`).join(' → ');
  text('pattern-summary', reviews.length === 0 ? '아직 검수 결과가 없습니다.' : state.iteration_count > 0 ? `점수 변화 ${scorePath}. 피드백을 반영한 초안을 다시 검수했습니다.` : `첫 검수 ${scorePath}. ${state.quality_score >= 4 ? '기준을 충족해 수정 단계 없이 완료했습니다.' : '현재까지 보완된 초안은 없습니다.'}`);
  el('reviews').replaceChildren(...reviews.map(reviewCard));
  const nodeNames = { process_audio: '입력 분석', sync_contacts: '주소록 동기화', critique_draft: '품질 검수', refine_draft: '초안 보완', send_email: '콘솔 발송' };
  el('node-trace').replaceChildren(...(state.events || []).map((node) => {
    const tag = document.createElement('span');
    tag.textContent = nodeNames[node] || node;
    if (node === 'refine_draft') tag.className = 'refinement-node';
    return tag;
  }));
  const contacts = Object.entries(state.contacts_db || {});
  text('contact-count', `${contacts.length}명`);
  el('contacts').replaceChildren(...contacts.map(([name, email]) => {
    const row = document.createElement('tr');
    for (const value of [name, email]) { const cell = document.createElement('td'); cell.textContent = value; row.appendChild(cell); }
    return row;
  }));
  el('copy-button').disabled = !state.body;
}
el('audio-file').addEventListener('change', () => {
  const file = el('audio-file').files[0];
  if (audioURL) URL.revokeObjectURL(audioURL);
  text('file-label', file ? file.name : '음성 파일을 선택하세요');
  el('audio-preview').hidden = !file;
  if (file) { audioURL = URL.createObjectURL(file); el('audio-preview').src = audioURL; }
});
el('mail-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const file = el('audio-file').files[0];
  if (!file) return status('먼저 음성 파일을 선택해 주세요.', 'error');
  if (file.size > 10 * 1024 * 1024) return status('음성 파일은 10 MB 이하여야 합니다.', 'error');
  busy(true);
  el('result').hidden = true;
  el('empty-state').hidden = false;
  el('history-detail').hidden = true;
  text('result-badge', 'PROCESSING');
  status('음성을 분석하고 메일을 검수하고 있습니다. 최대 2회 자동 보완합니다.', 'busy');
  try {
    const form = new FormData(); form.append('file', file);
    const upload = await api('/v1/voice-mail/upload', { method: 'POST', body: form });
    const result = await api('/v1/voice-mail/process', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ audio_path: upload.audio_path, thread_id: el('thread-id').value }) });
    render(result.state);
    status(result.state.delivery_status === 'simulated_sent_at_limit' ? '보완 한도에 도달했습니다. 메일과 검수 피드백을 확인해 주세요. 결과는 콘솔에 기록했습니다.' : '메일을 완성하고 결과를 콘솔에 기록했습니다. 실행 이력도 저장되었습니다.');
  } catch (error) { text('result-badge', 'FAILED'); status(error.message, 'error'); }
  finally { busy(false); }
});
el('history-button').addEventListener('click', async () => {
  if (!el('thread-id').reportValidity()) return;
  busy(true); status('저장된 실행 이력을 불러오고 있습니다.', 'busy');
  try {
    const data = await api(`/v1/voice-mail/${encodeURIComponent(el('thread-id').value)}/history`);
    render(data.state);
    el('history-detail').hidden = false;
    text('snapshot-count', `최근 ${data.snapshots.length}개`);
    el('snapshots').replaceChildren(...data.snapshots.map((s) => listItem(`${s.created_at ? new Date(s.created_at).toLocaleString('ko-KR') : ''} · ${(s.state.events || []).at(-1) || '시작'} · ${s.state.delivery_status || '준비'}`)));
    status('최근 상태와 단계별 이력을 불러왔습니다.');
  } catch (error) { status(error.message, 'error'); }
  finally { busy(false); }
});
el('copy-button').addEventListener('click', async () => {
  if (!currentState) return;
  try { await navigator.clipboard.writeText(`받는 사람: ${currentState.recipient_email}\n제목: ${currentState.subject}\n\n${currentState.body}`); status('메일 내용을 복사했습니다.'); }
  catch { status('복사하지 못했습니다. 메일 내용을 선택해서 복사해 주세요.', 'error'); }
});
