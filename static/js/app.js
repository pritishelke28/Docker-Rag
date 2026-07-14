const fileInput   = document.getElementById('file-input');
const docList     = document.getElementById('doc-list');
const resetBtn    = document.getElementById('reset-btn');
const chatForm    = document.getElementById('chat-form');
const chatInput   = document.getElementById('chat-input');
const sendBtn     = document.getElementById('send-btn');
const thread      = document.getElementById('thread');
const evidenceList = document.getElementById('evidence-list');

let history = []; // [{role, content}]

// ---------- helpers ----------
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function scrollThreadToBottom() {
  thread.scrollTop = thread.scrollHeight;
}

function addEntry(role, text, { loading = false } = {}) {
  const wrap = el('div', `entry entry-${role}${loading ? ' entry-loading' : ''}`);
  if (role !== 'system') {
    wrap.appendChild(el('div', 'entry-label', role === 'user' ? 'You' : 'Docket'));
  }
  const body = el('div', 'entry-body', text);
  wrap.appendChild(body);
  thread.appendChild(wrap);
  scrollThreadToBottom();
  return body; // return body node so caller can update text later
}

function renderEvidence(sources) {
  evidenceList.innerHTML = '';
  if (!sources || sources.length === 0) {
    evidenceList.appendChild(el('div', 'evidence-empty', 'No passages were cited for the last answer.'));
    return;
  }
  sources.forEach((s, i) => {
    const card = el('div', 'evidence-card');
    const tilt = (i % 2 === 0 ? -1 : 1) * (0.4 + Math.random() * 0.8);
    card.style.setProperty('--tilt', `${tilt}deg`);
    card.appendChild(el('div', 'evidence-source', `${s.source} · chunk ${s.chunk}`));
    card.appendChild(el('div', 'evidence-snippet', s.snippet + (s.snippet.length >= 240 ? '…' : '')));
    evidenceList.appendChild(card);
  });
}

async function refreshDocuments() {
  try {
    const res = await fetch('/api/documents');
    const data = await res.json();
    docList.innerHTML = '';
    if (!data.documents || data.documents.length === 0) {
      docList.appendChild(el('div', 'doc-empty', 'No documents filed yet.'));
      return;
    }
    data.documents.forEach(doc => {
      const chip = el('div', 'doc-chip');
      chip.appendChild(el('span', 'doc-chip-name', doc.name));
      chip.appendChild(el('span', 'doc-chip-meta', `${doc.chunks} passages`));
      docList.appendChild(chip);
    });
  } catch (e) {
    console.error('Failed to load documents', e);
  }
}

// ---------- upload ----------
fileInput.addEventListener('change', async () => {
  const file = fileInput.files[0];
  if (!file) return;

  const formData = new FormData();
  formData.append('file', file);

  const statusMsg = addEntry('system', `Filing "${file.name}"…`);

  try {
    const res = await fetch('/api/ingest', { method: 'POST', body: formData });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Upload failed');
    statusMsg.textContent = `Filed "${file.name}" — ${data.chunks} passages indexed.`;
    refreshDocuments();
  } catch (err) {
    statusMsg.textContent = `Couldn't file that document: ${err.message}`;
  } finally {
    fileInput.value = '';
  }
});

// ---------- reset ----------
resetBtn.addEventListener('click', async () => {
  if (!confirm('Clear every filed document? This cannot be undone.')) return;
  await fetch('/api/reset', { method: 'POST' });
  history = [];
  await refreshDocuments();
  renderEvidence([]);
  addEntry('system', 'All documents cleared. The desk is empty.');
});

// ---------- chat ----------
chatInput.addEventListener('input', () => {
  chatInput.style.height = 'auto';
  chatInput.style.height = Math.min(chatInput.scrollHeight, 140) + 'px';
});

chatInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    chatForm.requestSubmit();
  }
});

chatForm.addEventListener('submit', async (e) => {
  e.preventDefault();
  const message = chatInput.value.trim();
  if (!message) return;

  addEntry('user', message);
  history.push({ role: 'user', content: message });
  chatInput.value = '';
  chatInput.style.height = 'auto';
  sendBtn.disabled = true;

  const loadingBody = addEntry('assistant', 'Reading the filed documents…', { loading: true });

  try {
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message, history }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Something went wrong');

    loadingBody.parentElement.classList.remove('entry-loading');
    loadingBody.textContent = data.answer;
    history.push({ role: 'assistant', content: data.answer });
    renderEvidence(data.sources);
  } catch (err) {
    loadingBody.parentElement.classList.remove('entry-loading');
    loadingBody.textContent = `Error: ${err.message}`;
  } finally {
    sendBtn.disabled = false;
    scrollThreadToBottom();
  }
});

// ---------- init ----------
refreshDocuments();
