// SPDX-License-Identifier: Apache-2.0
  let sessionId = 'echo-' + Date.now();
  let cachedEchoVoice = null;
  let isSending = false;
  let isEchoSpeaking = false;

  const defaultCognition = {
    mode: 'quiet attention',
    emotional_momentum: { warmth: 0.55, concern: 0.16, curiosity: 0.35, focus: 0.50 },
    narrative_threads: []
  };

  function escapeHtml(text) {
    return String(text || '').replace(/[&<>'"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
  }

  function appendMsg(role, text, suppliedKeys, unsupportedClaims) {
    const chat = document.getElementById('chat');
    const div = document.createElement('div');
    div.className = `msg msg-${role}`;
    const safe = escapeHtml(text).replace(/\n/g, '<br>');
    div.innerHTML = role === 'user' ? `<div class="msg-label">YOU</div>${safe}` :
                    role === 'echo' ? `<div class="msg-label">ECHO</div>${safe}` : safe;
    if (suppliedKeys && suppliedKeys.length) {
      // Only what was supplied is known, not what influenced the reply.
      const note = document.createElement('div');
      note.className = 'msg-facts';
      note.textContent = 'Facts available for this reply: ' + suppliedKeys.join(', ');
      div.appendChild(note);
    }
    if (unsupportedClaims && unsupportedClaims.length) {
      const note = document.createElement('div');
      note.className = 'msg-facts';
      note.textContent = 'Not found in confirmed memories or recent messages: ' + unsupportedClaims.join(' ');
      div.appendChild(note);
    }
    chat.appendChild(div);
    chat.scrollTop = chat.scrollHeight;
  }

  function updateEstimatePanel(cog) {
    cog = cog || defaultCognition;
    document.getElementById('thinkMode').textContent = cog.mode || 'quiet attention';

    const bars = document.getElementById('emotionBars');
    const momentum = cog.emotional_momentum || {};
    bars.innerHTML = Object.entries(momentum).map(([k, v]) => {
      const pct = Math.round(Number(v || 0) * 100);
      return `<div class="bar-row"><div class="bar-label"><span>${escapeHtml(k)}</span><span>${pct}%</span></div><div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div></div>`;
    }).join('');

    document.getElementById('threads').innerHTML = (cog.narrative_threads || []).map(t => `• ${escapeHtml(t)}`).join('<br>') || 'No topic keywords found.';
  }

  function setFace(state) {
    const face = document.getElementById('echoFace');
    if (!face) return;
    if (state === 'alive') {
      face.src = '/echo-gif?' + Date.now();
      face.style.boxShadow = '0 0 45px rgba(204,0,255,0.95), 0 0 90px rgba(204,0,255,0.45)';
    } else {
      face.src = '/echo-image';
      face.style.boxShadow = '0 0 30px rgba(204,0,255,0.7), 0 0 60px rgba(204,0,255,0.3)';
    }
  }

  function waitForVoices(timeout = 1400) {
    return new Promise(resolve => {
      let voices = speechSynthesis.getVoices();
      if (voices.length) return resolve(voices);
      const done = () => resolve(speechSynthesis.getVoices());
      speechSynthesis.onvoiceschanged = done;
      setTimeout(done, timeout);
    });
  }

  async function chooseEchoVoice() {
    if (cachedEchoVoice) return cachedEchoVoice;
    if (!('speechSynthesis' in window)) return null;
    const voices = await waitForVoices();
    cachedEchoVoice =
      voices.find(v => /Google UK English Female/i.test(v.name)) ||
      voices.find(v => /Serena|Samantha|Victoria|Hazel|Susan/i.test(v.name)) ||
      voices.find(v => /Aria|Jenny|Zira|Google US English/i.test(v.name)) ||
      voices.find(v => /female|woman/i.test(v.name)) ||
      voices.find(v => /^en[-_]?gb/i.test(v.lang)) ||
      voices.find(v => /^en[-_]/i.test(v.lang)) ||
      voices[0] || null;
    return cachedEchoVoice;
  }

  function updateStopVoiceButton() {
    const stopBtn = document.getElementById('stopVoiceBtn');
    if (stopBtn) stopBtn.disabled = !isEchoSpeaking;
  }

  function stopEchoVoice() {
    if ('speechSynthesis' in window) {
      speechSynthesis.cancel();
    }
    isEchoSpeaking = false;
    updateStopVoiceButton();
    setFace('static');
  }

  async function speakEcho(text, onEnd) {
    if (!document.getElementById('voiceToggle').checked || !('speechSynthesis' in window)) {
      isEchoSpeaking = false;
      updateStopVoiceButton();
      if (onEnd) setTimeout(onEnd, 1200);
      return;
    }
    const utter = new SpeechSynthesisUtterance(text);
    const voice = await chooseEchoVoice();
    if (voice) {
      utter.voice = voice;
      utter.lang = voice.lang || 'en-GB';
    } else {
      utter.lang = 'en-GB';
    }
    // Gentle, airy delivery: calm pace, softly elevated pitch, lower volume.
    utter.pitch = 1.12;
    utter.rate = 0.84;
    utter.volume = 0.74;
    utter.onstart = () => {
      isEchoSpeaking = true;
      updateStopVoiceButton();
    };
    utter.onend = () => {
      isEchoSpeaking = false;
      updateStopVoiceButton();
      if (onEnd) onEnd();
    };
    utter.onerror = () => {
      isEchoSpeaking = false;
      updateStopVoiceButton();
      if (onEnd) onEnd();
    };
    speechSynthesis.cancel();
    speechSynthesis.speak(utter);
  }

  async function echoSendMessage(event) {
    if (event) {
      event.preventDefault();
      event.stopPropagation();
    }
    if (isSending) return false;

    const input = document.getElementById('msgInput');
    const sendBtn = document.getElementById('sendBtn');
    const apiInput = document.getElementById('apikey');
    const apiKey = apiInput ? apiInput.value.trim() : '';
    const msg = input ? input.value.trim() : '';

    if (!input) {
      alert('Message input not found.');
      return false;
    }
    if (!msg) {
      input.focus();
      return false;
    }

    isSending = true;
    if (sendBtn) {
      sendBtn.disabled = true;
      sendBtn.textContent = '...';
      sendBtn.style.opacity = '0.55';
      sendBtn.style.cursor = 'wait';
    }

    appendMsg('user', msg);
    input.value = '';

    setFace('alive');

    try {
      const res = await fetch('/chat', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({session_id: sessionId, message: msg, api_key: apiKey})
      });

      let data = {};
      try {
        data = await res.json();
      } catch (jsonError) {
        data = {error: 'Server returned a non-JSON response'};
      }

      if (data.cognition) updateEstimatePanel(data.cognition);

      if (!res.ok) {
        appendMsg('system', data.error || ('Server error: ' + res.status));
        setFace('static');
        return false;
      }

      if (data.reply) {
        if (data.context_notice) appendMsg('system', data.context_notice);
        appendMsg('echo', data.reply, data.supplied_keys, data.unsupported_claims);
        setMemoryPanel(data.memory_status || {}, data.dream_status || {});
        await speakEcho(data.reply, () => setFace('static'));
      } else {
        appendMsg('system', data.error || 'No reply received');
        setFace('static');
      }
    } catch(e) {
      appendMsg('system', 'Connection error: ' + (e && e.message ? e.message : e));
      setFace('static');
    } finally {
      isSending = false;
      if (sendBtn) {
        sendBtn.disabled = false;
        sendBtn.textContent = 'SEND';
        sendBtn.style.opacity = '1';
        sendBtn.style.cursor = 'pointer';
      }
      input.focus();
    }

    return false;
  }

  // Use a unique global function name to avoid browser conflicts.
  window.echoSendMessage = echoSendMessage;

  function bindChatInput() {
    const msgInput = document.getElementById('msgInput');
    const sendBtn = document.getElementById('sendBtn');

    if (sendBtn && !sendBtn.dataset.bound) {
      sendBtn.dataset.bound = 'true';
      sendBtn.type = 'button';
      sendBtn.addEventListener('click', function(e) {
        e.preventDefault();
        e.stopPropagation();
        echoSendMessage(e);
      });
    }

    if (msgInput && !msgInput.dataset.bound) {
      msgInput.dataset.bound = 'true';
      msgInput.addEventListener('keydown', function(e) {
        const isEnter = e.key === 'Enter' || e.code === 'Enter' || e.keyCode === 13;
        if (!isEnter) return;
        e.preventDefault();
        e.stopPropagation();
        echoSendMessage(e);
      });
      msgInput.focus();
    }
  }

  // Absolute safety: no form on this page is allowed to navigate with ?message=...
  document.addEventListener('submit', function(e) {
    e.preventDefault();
    e.stopPropagation();
    return false;
  }, true);

  function openKeyGuide() {
    const overlay = document.getElementById('keyGuideOverlay');
    if (!overlay) return;
    overlay.classList.add('open');
    overlay.setAttribute('aria-hidden', 'false');
    const closeBtn = document.getElementById('closeKeyGuideBtn');
    if (closeBtn) closeBtn.focus();
  }

  function closeKeyGuide() {
    const overlay = document.getElementById('keyGuideOverlay');
    if (!overlay) return;
    overlay.classList.remove('open');
    overlay.setAttribute('aria-hidden', 'true');
    const openBtn = document.getElementById('openKeyGuideBtn');
    if (openBtn) openBtn.focus();
  }

  function setMemoryPanel(memoryStatus, dreamStatus) {
    memoryStatus = memoryStatus || {};
    dreamStatus = dreamStatus || {};
    const sessions = document.getElementById('memorySessions');
    const facts = document.getElementById('memoryFacts');
    const dreams = document.getElementById('memoryDreams');
    const summary = document.getElementById('memorySummary');
    const preview = document.getElementById('dreamPreview');

    if (sessions) sessions.textContent = String(memoryStatus.sessions || 0);
    if (facts) facts.textContent = String(memoryStatus.facts_count || 0);
    if (dreams) dreams.textContent = String(dreamStatus.dream_count || 0);

    const summaryText = (memoryStatus.summary_preview || '').trim();
    if (summary) summary.textContent = summaryText || ((memoryStatus.pending_count || 0) + " suggestions to review");

    const recent = Array.isArray(dreamStatus.recent_dreams) ? dreamStatus.recent_dreams : [];
    const latest = recent.length ? recent[recent.length - 1].text : '';
    if (preview) preview.textContent = latest || 'No dream note yet.';
  }

  async function refreshMemoryPanel() {
    try {
      const res = await fetch('/memory-status');
      const data = await res.json();
      setMemoryPanel(data.memory_status || {}, data.dream_status || {});
    } catch (e) {
      // Silent UI failure; chat remains usable.
    }
  }

  async function loadWelcomeMemory() {
    try {
      const res = await fetch('/welcome');
      const data = await res.json();
      if (data.message) appendMsg('system', data.message);
      setMemoryPanel(data.memory_status || {}, data.dream_status || {});
    } catch (e) {
      refreshMemoryPanel();
    }
  }

  async function clearLocalMemory() {
    const ok = confirm("Clear all confirmed memories, suggestions, dream notes and original Echo JSON files in this data folder?");
    if (!ok) return;
    try {
      const res = await fetch('/clear-local-memory', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({})
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Could not clear local memory.");
      appendMsg('system', data.message || "Echo's local memory was cleared.");
      setMemoryPanel(data.memory_status || {}, data.dream_status || {});
    } catch (e) {
      appendMsg('system', 'Could not clear local memory.');
    }
  }

  function bindMemoryControls() {
    const clearBtn = document.getElementById('clearMemoryBtn');
    const stopVoiceBtn = document.getElementById('stopVoiceBtn');

    if (clearBtn && !clearBtn.dataset.bound) {
      clearBtn.dataset.bound = 'true';
      clearBtn.addEventListener('click', clearLocalMemory);
    }

    if (stopVoiceBtn && !stopVoiceBtn.dataset.bound) {
      stopVoiceBtn.dataset.bound = 'true';
      stopVoiceBtn.addEventListener('click', stopEchoVoice);
    }

    updateStopVoiceButton();
  }

  function bindKeyGuide() {
    const openBtn = document.getElementById('openKeyGuideBtn');
    const closeBtn = document.getElementById('closeKeyGuideBtn');
    const overlay = document.getElementById('keyGuideOverlay');

    if (openBtn && !openBtn.dataset.bound) {
      openBtn.dataset.bound = 'true';
      openBtn.addEventListener('click', openKeyGuide);
    }

    if (closeBtn && !closeBtn.dataset.bound) {
      closeBtn.dataset.bound = 'true';
      closeBtn.addEventListener('click', closeKeyGuide);
    }

    if (overlay && !overlay.dataset.bound) {
      overlay.dataset.bound = 'true';
      overlay.addEventListener('click', function(e) {
        if (e.target === overlay) closeKeyGuide();
      });
    }

    if (!document.body.dataset.keyGuideEscBound) {
      document.body.dataset.keyGuideEscBound = 'true';
      document.addEventListener('keydown', function(e) {
        if (e.key === 'Escape') closeKeyGuide();
      });
    }
  }

  window.addEventListener('DOMContentLoaded', () => {
    bindChatInput();
    bindKeyGuide();
    bindMemoryControls();

    const voiceToggle = document.getElementById('voiceToggle');
    if (voiceToggle && !voiceToggle.dataset.boundStop) {
      voiceToggle.dataset.boundStop = 'true';
      voiceToggle.addEventListener('change', () => {
        if (!voiceToggle.checked) stopEchoVoice();
      });
    }
    updateEstimatePanel(defaultCognition);
    const chat = document.getElementById('chat');
    if (chat) chat.innerHTML = '<div class="msg msg-system">Echo is ready — the simple public echo of Mistik.<br>Try /remember editor = Vim. A Groq key enables chat.</div>';
    loadWelcomeMemory();
    const msgInput = document.getElementById('msgInput');
    if (msgInput) msgInput.focus();
  });

  window.addEventListener('focus', refreshMemoryPanel);
  window.addEventListener('load', async () => {
    bindChatInput();
    await chooseEchoVoice();
  });
