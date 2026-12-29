const API = {
    async request(method, path, body, timeoutMs) {
        const opts = { method, credentials: 'same-origin' };
        if (body) {
            opts.headers = { 'Content-Type': 'application/json' };
            opts.body = JSON.stringify(body);
        }
        const controller = new AbortController();
        const timer = setTimeout(function() { controller.abort(); }, timeoutMs || 8000);
        opts.signal = controller.signal;
        try {
            const resp = await fetch(path, opts);
            const data = await resp.json();
            if (resp.status === 401) {
                App.user = null;
                App.navigate('#/login');
                throw new Error('请先登录');
            }
            if (!resp.ok) throw new Error(data.error || '请求失败');
            return data;
        } catch (e) {
            if (e && e.name === 'AbortError') throw new Error('请求超时');
            throw e;
        } finally {
            clearTimeout(timer);
        }
    },
    get(path) { return this.request('GET', path); },
    post(path, body, timeoutMs) { return this.request('POST', path, body, timeoutMs); },
    put(path, body) { return this.request('PUT', path, body); },
    del(path) { return this.request('DELETE', path); },

    register(username, password) { return this.post('/api/register', {username, password}); },
    login(username, password) { return this.post('/api/login', {username, password}); },
    logout() { return this.post('/api/logout'); },
    getProblems() { return this.get('/api/problems'); },
    getProblem(id) { return this.get('/api/problems/' + id); },
    submit(question_id, code, run_all, language = 'cpp') { return this.post('/api/submit', {question_id, code, language, run_all: !!run_all}); },
    getSubmission(id) { return this.get('/api/submissions/' + id); },
    getUserProfile() { return this.get('/api/user/profile'); },
    getUserSubmissions(page) { return this.get('/api/user/submissions?page=' + (page||1)); },
    getUserProgress() { return this.get('/api/user/progress'); },
    getProblemSets() { return this.get('/api/problem-sets'); },
    getProblemSet(id) { return this.get('/api/problem-sets/' + encodeURIComponent(id)); },
    getUserProposals() { return this.get('/api/user/proposals'); },
    getUserProposal(id) { return this.get('/api/user/proposals/' + id); },
    createUserProposal(data) { return this.post('/api/user/proposals', data); },
    updateUserProposal(id, data) { return this.put('/api/user/proposals/' + id, data); },
    getAdminProposals(status) { return this.get('/api/admin/proposals?status=' + (status || 'all')); },
    getAdminProposal(id) { return this.get('/api/admin/proposals/' + id); },
    updateAdminProposal(id, data) { return this.put('/api/admin/proposals/' + id, data); },
    getProposalTestCases(pid) { return this.get('/api/admin/proposals/' + pid + '/testcases'); },
    createProposalTestCase(pid, data) { return this.post('/api/admin/proposals/' + pid + '/testcases', data); },
    updateProposalTestCase(pid, tid, data) { return this.put('/api/admin/proposals/' + pid + '/testcases/' + tid, data); },
    deleteProposalTestCase(pid, tid) { return this.del('/api/admin/proposals/' + pid + '/testcases/' + tid); },
    approveProposal(id, data) { return this.post('/api/admin/proposals/' + id + '/approve', data); },
    rejectProposal(id, data) { return this.post('/api/admin/proposals/' + id + '/reject', data); },
    getAcceptedCode(qid) { return this.get('/api/user/ac-code/' + qid); },
    getAcceptedCodes(qid) { return this.get('/api/user/ac-codes/' + qid); },
    getAdminQuestions() { return this.get('/api/admin/questions'); },
    getAdminQuestion(id) { return this.get('/api/admin/questions/' + id); },
    createQuestion(data) { return this.post('/api/admin/questions', data); },
    updateQuestion(id, data) { return this.put('/api/admin/questions/' + id, data); },
    deleteQuestion(id) { return this.del('/api/admin/questions/' + id); },
    getTestCases(qid) { return this.get('/api/admin/questions/' + qid + '/testcases'); },
    createTestCase(qid, data) { return this.post('/api/admin/questions/' + qid + '/testcases', data); },
    updateTestCase(qid, tid, data) { return this.put('/api/admin/questions/' + qid + '/testcases/' + tid, data); },
    deleteTestCase(qid, tid) { return this.del('/api/admin/questions/' + qid + '/testcases/' + tid); },
    getBackgrounds() { return this.get('/api/backgrounds'); },
    deleteBackground() { return this.post('/api/backgrounds/delete'); },
    getAdminStats() { return this.get('/api/admin/stats'); },
    batchQuestions(action, ids) { return this.post('/api/admin/questions/batch', {action, ids: ids.join(',')}); },
    generateOutputs(code, input_data) { return this.post('/api/admin/reference/generate', {code, input_data}, 120000); },
    getAdminUsers(page, search) { return this.get('/api/admin/users?page=' + (page||1) + (search ? '&search=' + encodeURIComponent(search) : '')); },
    deleteUser(id) { return this.del('/api/admin/users/' + id); },
    toggleUserAdmin(id, is_admin) { return this.put('/api/admin/users/' + id + '/admin', {is_admin}); },
    banUser(id, is_banned) { return this.put('/api/admin/users/' + id + '/ban', {is_banned}); },
    resetUserPassword(id, password) { return this.put('/api/admin/users/' + id + '/password', {password}); },
    getAdminDiscussions(page, search) { return this.get('/api/admin/discussions?page=' + (page||1) + (search ? '&search=' + encodeURIComponent(search) : '')); },
    getAdminDiscussionReplies(id) { return this.get('/api/admin/discussions/' + id + '/replies'); },
    getAnnouncements() { return this.get('/api/announcements'); },
    getAdminAnnouncements() { return this.get('/api/admin/announcements'); },
    createAnnouncement(data) { return this.post('/api/admin/announcements', data); },
    updateAnnouncement(id, data) { return this.put('/api/admin/announcements/' + id, data); },
    deleteAnnouncement(id) { return this.del('/api/admin/announcements/' + id); },
    uploadAvatar(formData) {
        return fetch('/api/user/avatar/upload', { method: 'POST', credentials: 'same-origin', body: formData })
            .then(r => r.json().then(d => { if (!r.ok) throw new Error(d.error || '上传失败'); return d; }));
    },
    deleteAvatar() { return this.del('/api/user/avatar'); },
    getDiscussions(page) { return this.get('/api/discussions?page=' + (page||1)); },
    getDiscussion(id) { return this.get('/api/discussions/' + id); },
    createDiscussion(content) { return this.post('/api/discussions', {content}); },
    deleteDiscussion(id) { return this.del('/api/discussions/' + id); },
    likeDiscussion(id) { return this.post('/api/discussions/' + id + '/like'); },
    unlikeDiscussion(id) { return this.del('/api/discussions/' + id + '/like'); },
    createDiscussionReply(id, content, parentReplyId) {
        return this.post('/api/discussions/' + id + '/replies', parentReplyId ? {content, parent_reply_id: String(parentReplyId)} : {content});
    },
    deleteDiscussionReply(did, rid) { return this.del('/api/discussions/' + did + '/replies/' + rid); },
    likeDiscussionReply(did, rid) { return this.post('/api/discussions/' + did + '/replies/' + rid + '/like'); },
    unlikeDiscussionReply(did, rid) { return this.del('/api/discussions/' + did + '/replies/' + rid + '/like'); },
    getComments(qid, page) { return this.get('/api/problems/' + qid + '/comments?page=' + (page||1)); },
    createComment(qid, content) { return this.post('/api/problems/' + qid + '/comments', {content}); },
    deleteComment(qid, cid) { return this.del('/api/problems/' + qid + '/comments/' + cid); },
    likeComment(qid, cid) { return this.post('/api/problems/' + qid + '/comments/' + cid + '/like'); },
    unlikeComment(qid, cid) { return this.del('/api/problems/' + qid + '/comments/' + cid + '/like'); },
    createCommentReply(qid, cid, content, parentReplyId) {
        return this.post('/api/problems/' + qid + '/comments/' + cid + '/replies', parentReplyId ? {content, parent_reply_id: String(parentReplyId)} : {content});
    },
    deleteCommentReply(qid, cid, rid) { return this.del('/api/problems/' + qid + '/comments/' + cid + '/replies/' + rid); },
    likeCommentReply(qid, cid, rid) { return this.post('/api/problems/' + qid + '/comments/' + cid + '/replies/' + rid + '/like'); },
    unlikeCommentReply(qid, cid, rid) { return this.del('/api/problems/' + qid + '/comments/' + cid + '/replies/' + rid + '/like'); },
    getLeaderboard() { return this.get('/api/leaderboard'); },
    getMyRank() { return this.get('/api/leaderboard/my-rank'); },
    getPublicUserProfile(id) { return this.get('/api/users/' + id + '/public'); },
    getConversations() { return this.get('/api/messages/conversations'); },
    createConversation(peer_id) { return this.post('/api/messages/conversations', {peer_id}); },
    getMessages(conv_id, page) { return this.get('/api/messages/conversations/' + conv_id + '?page=' + (page||1)); },
    sendMessage(conv_id, content) { return this.post('/api/messages/conversations/' + conv_id, {content}); },
    getUnreadCount() { return this.get('/api/messages/unread-count'); },
    markRead(conv_id) { return this.post('/api/messages/read/' + conv_id); },
    recallMessage(msg_id) { return this.post('/api/messages/recall/' + msg_id); },
};
