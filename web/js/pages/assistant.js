async function renderAssistant(main) {
    await App.ensureAuth();
    var prefs = { default_difficulty: '', skip_solved: false, focus_topics: [] };
    try {
        prefs = await agentRequest('GET', '/api/agent/prefs');
    } catch (e) {
        if (e.status === 401) {
            App.user = null;
            App.navigate('#/login');
            return;
        }
    }

    var conversationId = null;
    var difficultyTouched = false;
    var skipTouched = false;
    var sending = false;
    var loadToken = 0;
    var historyQuery = '';
    var historyTimer = null;
    var historyItems = [];
    var avatarHtml = '<svg width="18" height="18" viewBox="0 0 32 32"><path d="M7.5 21 Q7.5 10.5 16 8.5 Q24.5 10.5 24.5 21 L24.5 22.5 Q24.5 24.5 16 24.5 Q7.5 24.5 7.5 22.5 Z" fill="#ead8ec" stroke="#5a4a5c" stroke-width="0.9"/><line x1="14.3" y1="15.2" x2="14.3" y2="18.2" stroke="#2a1a28" stroke-width="1.1" stroke-linecap="round"/><line x1="17.7" y1="15.2" x2="17.7" y2="18.2" stroke="#2a1a28" stroke-width="1.1" stroke-linecap="round"/></svg>';

    main.innerHTML = ''
        + '<div class="assistant-page">'
        + '<aside class="assistant-history" id="assistant-history">'
        + '<div class="assistant-history-head"><span>历史记录</span>'
        + '<button type="button" class="assistant-history-close" id="assistant-history-close">关闭</button></div>'
        + '<input id="assistant-search" class="assistant-history-search" type="search" maxlength="100" placeholder="查找历史聊天" autocomplete="off">'
        + '<div id="assistant-history-list" class="assistant-history-list"></div>'
        + '</aside>'
        + '<div class="assistant-history-backdrop" id="assistant-history-backdrop"></div>'
        + '<div class="assistant-main">'
        + '<header class="assistant-top">'
        + '<h2 class="assistant-top-title">题目助手</h2>'
        + '<div class="assistant-controls">'
        + '<label class="assistant-chip">难度 '
        + '<select id="assistant-difficulty">'
        + '<option value="">不限</option>'
        + '<option value="简单">简单</option>'
        + '<option value="中等">中等</option>'
        + '<option value="困难">困难</option>'
        + '</select></label>'
        + '<label class="assistant-chip assistant-skip"><input type="checkbox" id="assistant-skip"> 跳过已 AC</label>'
        + '<button type="button" class="assistant-new assistant-history-toggle" id="assistant-history-open">历史</button>'
        + '<button type="button" class="assistant-new" id="assistant-new">新对话</button>'
        + '</div></header>'
        + '<div class="assistant-stage">'
        + '<div id="assistant-empty" class="assistant-empty">'
        + '<h2>今天想练什么？</h2>'
        + '<p>可以从公开题库里找题，也可以让我讲某一道题的思路。以前的对话留在历史记录里，可以再打开。</p>'
        + '<div class="assistant-suggestions">'
        + '<button type="button" class="assistant-suggest">推荐几道入门题</button>'
        + '<button type="button" class="assistant-suggest">找几道动态规划的中等题</button>'
        + '<button type="button" class="assistant-suggest">我的刷题进度</button>'
        + '</div></div>'
        + '<div id="assistant-log" class="assistant-log" hidden></div>'
        + '</div>'
        + '<form id="assistant-form" class="assistant-composer">'
        + '<div class="assistant-composer-box">'
        + '<textarea id="assistant-input" rows="1" maxlength="4000" placeholder="推荐入门题，或追问“第一道怎么做”"></textarea>'
        + '<button type="submit" class="assistant-send" id="assistant-send" aria-label="发送" disabled>'
        + '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        + '<path d="M12 19V5"></path><path d="M5 12l7-7 7 7"></path>'
        + '</svg></button></div>'
        + '<p class="assistant-note">推荐不给完整解法，讲解只到步骤和复杂度</p>'
        + '</form></div></div>';

    var difficulty = document.getElementById('assistant-difficulty');
    var skip = document.getElementById('assistant-skip');
    var empty = document.getElementById('assistant-empty');
    var log = document.getElementById('assistant-log');
    var form = document.getElementById('assistant-form');
    var input = document.getElementById('assistant-input');
    var send = document.getElementById('assistant-send');
    var suggestions = main.querySelectorAll('.assistant-suggest');
    var history = document.getElementById('assistant-history');
    var historyList = document.getElementById('assistant-history-list');
    var historySearch = document.getElementById('assistant-search');
    var historyBackdrop = document.getElementById('assistant-history-backdrop');
    difficulty.value = prefs.default_difficulty || '';
    skip.checked = !!prefs.skip_solved;

    function fitComposer() {
        input.style.height = 'auto';
        input.style.height = Math.min(input.scrollHeight, 160) + 'px';
    }

    function syncSend() {
        send.disabled = sending || !input.value.trim();
    }

    function showEmpty() {
        log.innerHTML = '';
        log.hidden = true;
        empty.hidden = false;
    }

    function showThread() {
        empty.hidden = true;
        log.hidden = false;
    }

    function stick() {
        log.scrollTop = log.scrollHeight;
    }

    function openHistoryDrawer() {
        history.classList.add('is-open');
        historyBackdrop.classList.add('is-open');
    }

    function closeHistoryDrawer() {
        history.classList.remove('is-open');
        historyBackdrop.classList.remove('is-open');
    }

    function lockHistory(locked) {
        var newer = document.getElementById('assistant-new');
        var opener = document.getElementById('assistant-history-open');
        if (newer) newer.disabled = locked;
        if (opener) opener.disabled = locked;
        var items = historyList.querySelectorAll('.assistant-history-item');
        Array.prototype.forEach.call(items, function (button) { button.disabled = locked; });
    }

    function formatHistoryTime(value) {
        if (!value) return '';
        var date = new Date(String(value).replace(' ', 'T'));
        if (isNaN(date.getTime())) return '';
        var now = new Date();
        var hh = String(date.getHours()).padStart(2, '0');
        var mm = String(date.getMinutes()).padStart(2, '0');
        var sameDay = date.getFullYear() === now.getFullYear()
            && date.getMonth() === now.getMonth()
            && date.getDate() === now.getDate();
        if (sameDay) return hh + ':' + mm;
        return (date.getMonth() + 1) + '月' + date.getDate() + '日 ' + hh + ':' + mm;
    }

    function renderHistory() {
        historyList.innerHTML = '';
        if (!historyItems.length) {
            var note = document.createElement('p');
            note.className = 'assistant-history-empty';
            note.textContent = historyQuery ? '没有匹配的记录' : '还没有对话';
            historyList.appendChild(note);
            return;
        }
        historyItems.forEach(function (item) {
            var button = document.createElement('button');
            button.type = 'button';
            button.className = 'assistant-history-item';
            if (item.id === conversationId) button.classList.add('is-active');
            if (sending) button.disabled = true;
            var title = document.createElement('span');
            title.className = 'assistant-history-title';
            title.textContent = item.title || '未命名对话';
            var time = document.createElement('span');
            time.className = 'assistant-history-time';
            time.textContent = formatHistoryTime(item.updated_at);
            button.appendChild(title);
            if (time.textContent) button.appendChild(time);
            button.addEventListener('click', function () { openConversation(item.id); });
            historyList.appendChild(button);
        });
    }

    async function refreshHistory() {
        var path = '/api/agent/conversations';
        if (historyQuery) path += '?q=' + encodeURIComponent(historyQuery);
        try {
            var data = await agentRequest('GET', path);
            historyItems = data.conversations || [];
            renderHistory();
        } catch (e) {
            if (e.status === 401) {
                App.user = null;
                App.navigate('#/login');
                return;
            }
            if (!historyItems.length) {
                historyList.innerHTML = '';
                var note = document.createElement('p');
                note.className = 'assistant-history-empty';
                note.textContent = '历史记录暂时打不开';
                historyList.appendChild(note);
            }
        }
    }

    function appendTurn(userText, saved) {
        var turn = document.createElement('section');
        turn.className = 'assistant-turn';
        var userRow = document.createElement('div');
        userRow.className = 'assistant-row assistant-row-user';
        var ask = document.createElement('div');
        ask.className = 'assistant-bubble assistant-bubble-user';
        ask.textContent = userText;
        userRow.appendChild(ask);
        var botRow = document.createElement('div');
        botRow.className = 'assistant-row assistant-row-bot';
        var avatar = document.createElement('span');
        avatar.className = 'assistant-avatar';
        avatar.setAttribute('aria-hidden', 'true');
        avatar.innerHTML = avatarHtml;
        var botBody = document.createElement('div');
        botBody.className = 'assistant-bot-body';
        var thinking = null;
        if (!saved) {
            thinking = document.createElement('div');
            thinking.className = 'assistant-thinking';
            thinking.setAttribute('aria-label', '正在回答');
            thinking.innerHTML = '<i></i><i></i><i></i>';
            botBody.appendChild(thinking);
        }
        var reply = document.createElement('div');
        reply.className = 'assistant-reply';
        var explanation = document.createElement('div');
        explanation.className = 'assistant-explanation';
        explanation.style.display = 'none';
        var cards = document.createElement('div');
        cards.className = 'assistant-cards';
        botBody.appendChild(reply);
        botBody.appendChild(explanation);
        botBody.appendChild(cards);
        botRow.appendChild(avatar);
        botRow.appendChild(botBody);
        turn.appendChild(userRow);
        turn.appendChild(botRow);
        log.appendChild(turn);
        return { reply: reply, explanation: explanation, cards: cards, botBody: botBody, thinking: thinking };
    }

    async function openConversation(id) {
        if (sending || id == null) return;
        var token = ++loadToken;
        conversationId = id;
        renderHistory();
        showThread();
        log.innerHTML = '';
        var loading = document.createElement('p');
        loading.className = 'assistant-history-empty';
        loading.textContent = '正在打开记录…';
        log.appendChild(loading);
        closeHistoryDrawer();
        try {
            var data = await agentRequest('GET', '/api/agent/conversations/' + id);
            if (token !== loadToken || sending) return;
            log.innerHTML = '';
            (data.turns || []).forEach(function (turn) {
                var parts = appendTurn(turn.user || '', true);
                parts.reply.textContent = turn.reply || '';
                renderAssistantCards(parts.cards, turn.problems);
            });
            if (!log.children.length) showEmpty();
            stick();
        } catch (e) {
            if (token !== loadToken || sending) return;
            log.innerHTML = '';
            showEmpty();
            if (e.status === 401) {
                App.user = null;
                App.navigate('#/login');
                return;
            }
            conversationId = null;
            renderHistory();
            showToast(e.message || '打不开这条记录', 'error');
            refreshHistory();
        }
    }

    difficulty.addEventListener('change', function () { difficultyTouched = true; });
    skip.addEventListener('change', function () { skipTouched = true; });
    input.addEventListener('input', function () {
        fitComposer();
        syncSend();
    });
    input.addEventListener('keydown', function (event) {
        if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            if (sending || !input.value.trim()) return;
            if (typeof form.requestSubmit === 'function') form.requestSubmit();
            else form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
        }
    });
    document.getElementById('assistant-new').addEventListener('click', function () {
        if (sending) return;
        loadToken += 1;
        conversationId = null;
        showEmpty();
        renderHistory();
        closeHistoryDrawer();
        input.focus();
    });
    document.getElementById('assistant-history-open').addEventListener('click', openHistoryDrawer);
    document.getElementById('assistant-history-close').addEventListener('click', closeHistoryDrawer);
    historyBackdrop.addEventListener('click', closeHistoryDrawer);
    historySearch.addEventListener('input', function () {
        historyQuery = historySearch.value.trim();
        if (historyTimer) clearTimeout(historyTimer);
        historyTimer = setTimeout(refreshHistory, 200);
    });
    Array.prototype.forEach.call(suggestions, function (button) {
        button.addEventListener('click', function () {
            if (sending) return;
            input.value = button.textContent;
            fitComposer();
            syncSend();
            if (typeof form.requestSubmit === 'function') form.requestSubmit();
            else form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
        });
    });

    form.addEventListener('submit', async function (event) {
        event.preventDefault();
        if (sending) return;
        var text = input.value.trim();
        if (!text) return;
        loadToken += 1;
        var pendingLoad = log.querySelector('.assistant-history-empty');
        if (pendingLoad) pendingLoad.remove();
        sending = true;
        lockHistory(true);
        syncSend();
        input.disabled = true;
        showThread();
        var parts = appendTurn(text, false);
        var reply = parts.reply;
        var explanation = parts.explanation;
        var cards = parts.cards;
        var botBody = parts.botBody;
        var thinking = parts.thinking;
        stick();
        input.value = '';
        fitComposer();

        var payload = { conversation_id: conversationId, message: text };
        if (difficultyTouched) payload.difficulty = difficulty.value;
        if (skipTouched) payload.skip_solved = skip.checked;

        var started = false;
        function dropThinking() {
            if (thinking && thinking.parentNode) thinking.parentNode.removeChild(thinking);
        }
        function markStarted() {
            if (started) return;
            started = true;
            dropThinking();
        }

        var completed = false;
        var aborted = false;
        try {
            var response = await fetch('/api/agent/chat', {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            if (response.status === 401) {
                aborted = true;
                App.user = null;
                App.navigate('#/login');
                return;
            }
            if (!response.ok) {
                markStarted();
                var errBody = await response.json().catch(function () { return {}; });
                reply.textContent = errBody.message || '助手暂时无法回答';
            } else {
                await readAgentStream(response, {
                    onMeta: function (data) {
                        if (data && data.conversation_id != null) conversationId = data.conversation_id;
                    },
                    onDelta: function (data) {
                        if (!data || !data.text) return;
                        markStarted();
                        if (data.field === 'explanation') {
                            explanation.style.display = '';
                            explanation.textContent += data.text;
                        } else {
                            reply.textContent += data.text;
                        }
                        stick();
                    },
                    onDone: function (data) {
                        if (completed === 'error') return;
                        markStarted();
                        completed = true;
                        renderAssistantCards(cards, data && data.problems);
                        stick();
                        refreshHistory();
                    },
                    onError: function () {
                        completed = 'error';
                        cards.innerHTML = '';
                    }
                });
            }
        } catch (e) {
            completed = false;
        } finally {
            dropThinking();
            if (!aborted && completed !== true) {
                var note = document.createElement('p');
                note.className = 'assistant-incomplete';
                note.textContent = '本轮没有完成';
                botBody.appendChild(note);
                stick();
            }
            sending = false;
            lockHistory(false);
            input.disabled = false;
            syncSend();
            input.focus();
        }
    });

    fitComposer();
    var loadingNote = document.createElement('p');
    loadingNote.className = 'assistant-history-empty';
    loadingNote.textContent = '正在加载…';
    historyList.appendChild(loadingNote);
    refreshHistory();
    input.focus();
}

function renderAssistantCards(container, problems) {
    container.innerHTML = '';
    (problems || []).forEach(function (problem) {
        var link = document.createElement('a');
        link.className = 'assistant-card';
        link.href = problem.href || '#/problems/' + problem.id;
        var head = document.createElement('div');
        head.className = 'assistant-card-head';
        var no = document.createElement('span');
        no.className = 'assistant-no';
        no.textContent = '#' + (problem.display_index != null ? problem.display_index : '');
        var title = document.createElement('span');
        title.className = 'assistant-title';
        title.textContent = problem.title || '';
        var diff = document.createElement('span');
        diff.className = 'assistant-diff';
        diff.textContent = problem.difficulty || '';
        if (problem.difficulty) diff.setAttribute('data-diff', problem.difficulty);
        head.appendChild(no);
        head.appendChild(title);
        if (problem.difficulty) head.appendChild(diff);
        var reason = document.createElement('p');
        reason.className = 'assistant-reason';
        reason.textContent = problem.reason || '';
        link.appendChild(head);
        if (problem.reason) link.appendChild(reason);
        container.appendChild(link);
    });
}

async function readAgentStream(response, handlers) {
    var reader = response.body.getReader();
    var decoder = new TextDecoder();
    var buffer = '';
    while (true) {
        var chunk = await reader.read();
        if (chunk.done) break;
        buffer += decoder.decode(chunk.value, { stream: true });
        var parts = buffer.split('\n\n');
        buffer = parts.pop();
        parts.forEach(function (block) { dispatchAgentEvent(block, handlers); });
    }
    if (buffer.trim()) dispatchAgentEvent(buffer, handlers);
}

function dispatchAgentEvent(block, handlers) {
    var event = 'message';
    var data = '';
    block.split('\n').forEach(function (line) {
        if (line.indexOf('event:') === 0) event = line.slice(6).trim();
        else if (line.indexOf('data:') === 0) data += line.slice(5).trim();
    });
    if (!data) return;
    var payload = {};
    try { payload = JSON.parse(data); } catch (e) { return; }
    if (event === 'meta' && handlers.onMeta) handlers.onMeta(payload);
    else if (event === 'delta' && handlers.onDelta) handlers.onDelta(payload);
    else if (event === 'done' && handlers.onDone) handlers.onDone(payload);
    else if (event === 'error' && handlers.onError) handlers.onError(payload);
}

async function agentRequest(method, path) {
    var response = await fetch(path, { method: method, credentials: 'same-origin' });
    var data = await response.json().catch(function () { return {}; });
    if (!response.ok) {
        var error = new Error(data.message || '请求失败');
        error.status = response.status;
        throw error;
    }
    return data;
}
