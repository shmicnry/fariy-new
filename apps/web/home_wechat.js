// Drafts and read receipts live only in this panel. Nothing is queued for delivery.
const manual = '手工接力：复制草稿后，自己在微信中核对联系人、粘贴并发送。';
const uncertain = '发送结果不确定。请先核实微信中的消息记录，并手动清空遗留的草稿，避免重复发送。';
const hints = {
    wechat_desktop_required: '请启用居家活动，勾选“允许操作这台 Mac 的桌面”和“操作应用”，然后保存。',
    wechat_not_allowed: '请在“授权范围”添加 WeChat 或微信，勾选“允许技能启动允许列表中的应用”并保存。',
    wechat_disabled: '临时授权已失效，请重新启用微信。',
    wechat_preview_expired: '凭证已失效，请重新读取当前单聊。',
    wechat_read_unavailable: '当前桌面助手无法安全读取单聊。' + manual,
    wechat_send_unavailable: '当前桌面助手无法安全发送。' + manual,
    wechat_target_mismatch: '联系人与当前会话不符，请核对微信标题。',
    wechat_not_direct: '仅支持可验证的单聊，请切换到联系人单聊。',
    wechat_chat_unverified: '无法确定会话身份。' + manual,
    wechat_editor_not_empty: '微信输入框已有内容，请先自行处理。',
    accessibility_permission_required: '请在 Mac 的辅助功能设置中授权 Fairy Desktop。',
    login_required: '请在 Mac 上自行登录微信。',
    focus_mismatch: '请将后端 Mac 的微信单聊窗口切到前台并保持可见。',
    unsafe_focus: '微信窗口无法安全操作，请先关闭浮窗或对话框。',
    wechat_busy: '上一次微信操作尚未结束，请先处理后端 Mac 上的确认窗口。',
    wechat_native_declined: '已在后端 Mac 取消，或确认窗口已超时。',
    wechat_authorization_expired: '本次操作已撤销或超时，请重新读取单聊。',
    wechat_draft_remaining: '未点击发送。微信输入框可能留有正文，请核对联系人并手动清空草稿。',
};

function explain(error, fallback) {
    const code = /^\d+ "([a-z_]+)"$/.exec(error.message)?.[1];
    return hints[code] || fallback;
}

export async function wechatPanel({ui, section, bar, note, input, check}) {
    const {api, el, button, validateFields} = ui;
    const area = section('微信单聊');
    const post = (name, data) => api('home/wechat/' + name, 'POST', data);
    const status = note('');
    status.setAttribute('role', 'status');
    area.append(note('每次授权最长 15 分钟。只在你点击读取时查看指定单聊，正文不写入历史，也不交给模型。'), status);
    let state;
    try {
        state = await api('home/wechat/status');
    } catch {
        status.textContent = '请先启用本机居家活动，并确认后端支持微信单聊。';
        return;
    }
    if (!state.allowed) {
        status.textContent = hints[state.reason] || '请检查微信和桌面授权。';
        return;
    }

    const fields = el('div');
    const messages = el('div');
    const review = el('div', undefined, 'memory-row');
    const receipt = el('div');
    let ticket, ticketTimer, leaseTimer, pending, generation = 0, enabled = false, sending = false;
    const revoke = token => token && post('cancel', {token}).catch(() => {});
    const clear = (erase = false, cancel = true) => {
        ++generation;
        clearTimeout(ticketTimer);
        if (cancel && pending) {
            const request = pending;
            pending = null;
            post('cancel', request).catch(() => {});
        }
        if (cancel) revoke(ticket?.token);
        ticket = null;
        messages.replaceChildren();
        receipt.replaceChildren();
        review.hidden = true;
        verified.checked = false;
        if (erase) {
            for (const field of [target, draft]) {
                field.value = '';
                field.dispatchEvent(new Event('input'));
            }
        }
    };
    const activate = seconds => {
        clearTimeout(leaseTimer);
        enabled = seconds > 0;
        fields.hidden = !enabled;
        enable.hidden = enabled;
        disable.hidden = !enabled;
        if (enabled) {
            status.textContent = '本次授权剩余约 ' + Math.ceil(seconds / 60) + ' 分钟。';
            leaseTimer = setTimeout(() => activate(0), seconds * 1000);
        } else {
            clear(true);
            status.textContent = '微信单聊未启用。';
        }
    };
    const enable = button('启用微信 15 分钟', async () => {
        try {
            const result = await post('enable', {enabled: true});
            activate(result.expires_in);
        } catch (error) {
            status.textContent = explain(error, '启用失败，请检查授权并刷新页面。');
        }
        return false;
    });
    const disable = button('停用微信', async () => {
        activate(0);
        try {
            await post('disable');
        } catch {
            status.textContent = '未能确认停用，请刷新后核实。';
        }
        return false;
    });
    area.append(bar(enable, disable), fields);
    const open = button('打开微信', async () => {
        if (!enabled || sending) return false;
        clear();
        try {
            await post('open');
            status.textContent = '请在 Mac 上自行选择并核对单聊。';
        } catch (error) {
            status.textContent = explain(error, '无法打开微信，请在 Mac 上自行打开。');
        }
        return false;
    }, 'secondary');
    fields.append(note('在后端 Mac 上选中单聊，点入空白输入框并保持微信在前台。建议从另一台设备的管理页操作。'),
        note('每次读取、发送都需在后端 Mac 上核对弹窗并允许。默认取消，20 秒后自动关闭。请拒绝你没有发起的请求。'));
    const target = input(fields, '微信联系人', 'input', {required: true, maxChars: 80, help: '逐字填写当前单聊标题。'});

    // An edit, close or newer read supersedes even a reply still in flight.
    const accept = (reply, version) => {
        if (version !== generation || !enabled || reply.target !== target.value) {
            revoke(reply.token);
            return false;
        }
        clearTimeout(ticketTimer);
        ticket = reply.token ? {token: reply.token, target: reply.target, text: reply.text} : null;
        ticketTimer = setTimeout(() => {
            clear(true, false);
            status.textContent = '本次内容已清空。需要时请重新读取。';
        }, 1000 * (reply.expires_in || 120));
        return true;
    };
    const read = button('读取当前单聊', async () => {
        if (!enabled || sending || !validateFields(target)) return false;
        clear();
        const version = generation;
        pending = {};
        status.textContent = '请在后端 Mac 上核对联系人，允许本次读取。';
        try {
            const result = await post('read', {target: target.value});
            if (!accept(result, version)) return false;
            messages.append(el('h4', '当前单聊 · ' + result.target));
            for (const message of result.messages) messages.append(el('p', message));
            if (!result.messages.length) messages.append(note('未找到可见的最近消息。'));
            status.textContent = result.can_send ? '已核对单聊，请在两分钟内预览回复。' :
                '未取得可用于发送的会话凭证。' + manual;
        } catch (error) {
            if (version === generation) status.textContent = explain(error, '无法核对当前单聊。' + manual);
        } finally {
            pending = null;
        }
        return false;
    });
    fields.append(bar(open, read), messages);
    const draft = input(fields, '回复草稿', 'input', {required: true, maxChars: 500, help: '只支持单行文字。复制到的是当前浏览器所在设备的剪贴板。'});
    for (const field of [target, draft]) {
        Object.assign(field, {autocomplete: 'off', spellcheck: false, autocapitalize: 'off'});
        field.setAttribute('autocorrect', 'off');
        field.addEventListener('input', () => {
            if (field === target) {
                const hadContact = Boolean(ticket);
                clear();
                if (hadContact && draft.value) {
                    draft.value = '';
                    draft.dispatchEvent(new Event('input'));
                }
            } else if (ticket?.text) {
                clear();
                status.textContent = '已修改草稿，请重新读取单聊并预览。';
            } else ++generation;
        });
    }
    const copy = button('复制草稿', async () => {
        if (!enabled || sending || !validateFields(draft)) return false;
        clear();
        try {
            await navigator.clipboard.writeText(draft.value);
            status.textContent = '已复制，请在微信中自行核对联系人并发送。';
        } catch {
            status.textContent = '浏览器无法复制，请手动选择并复制草稿。';
        }
        return false;
    }, 'secondary');
    const preview = button('预览回复', async () => {
        if (!enabled || sending || !validateFields(target, draft)) return false;
        if (!ticket || ticket.text || target.value !== ticket.target) {
            status.textContent = '如需由 Fairy 发送，请先读取当前单聊。' + manual;
            return false;
        }
        const version = ++generation;
        try {
            const result = await post('preview', {target: target.value, text: draft.value, token: ticket.token});
            if (!accept(result, version)) return false;
            receipt.replaceChildren(el('h4', '收件人 · ' + result.target), el('pre', result.text),
                note('请在 ' + result.expires_in + ' 秒内确认。修改内容将使本次预览失效。'));
            verified.checked = false;
            review.hidden = false;
            status.textContent = '尚未发送，请逐字核对。';
        } catch (error) {
            if (version === generation) {
                clear();
                status.textContent = explain(error, '无法预览，请重新读取单聊。');
            }
        }
        return false;
    });
    const cancel = button('取消并清空', async () => {
        const waiting = Boolean(pending);
        clear(true);
        status.textContent = waiting ? '已请求撤销，请同时在 Mac 上取消弹窗。已执行的操作无法撤回。' :
            '已清空本次单聊和草稿。';
        return false;
    }, 'secondary');
    fields.append(bar(preview, copy, cancel), review);
    review.append(receipt);
    const verified = check(review, '我已核对收件人和正文', false);
    const confirm = button('确认发送', async () => {
        if (!enabled || sending || !ticket?.text || !verified.checked || review.hidden ||
            target.value !== ticket.target || draft.value !== ticket.text) return false;
        const request = {...ticket, confirmed: true};
        sending = true;
        clear(true, false);
        pending = {token: request.token};
        status.textContent = '请在后端 Mac 上核对收件人及完整正文，允许本次发送。请勿重复操作。';
        try {
            await post('confirm', request);
            status.textContent = uncertain;
        } catch (error) {
            status.textContent = explain(error, uncertain);
        } finally {
            sending = false;
            pending = null;
        }
        return false;
    }, 'danger');
    review.append(bar(confirm));
    review.hidden = true;
    area.addEventListener('toggle', () => { if (!area.open) clear(true); });
    activate(state.enabled ? state.expires_in : 0);
}
