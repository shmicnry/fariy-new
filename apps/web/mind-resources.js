import {fileList} from './mind-files.js';
import {desktopPanel} from './home_desktop.js';

const installStates = {
    pending:'待确认下载', approved:'正在处理', downloaded:'下载已校验', installed:'已安装，等待试用',
    testing:'正在试用', verified:'试用通过', uninstalled:'已卸载', denied:'已拒绝', revoked:'已撤销', failed:'验证失败'
};
const transitions = {
    pending:['download', '允许下载'], downloaded:['install', '允许安装'], installed:['trial', '试运行两个样例']
};
const knownId = id => typeof id === 'string' && /^[0-9a-f-]{36}$/.test(id);
const hash = text => typeof text === 'string' && /^[a-f0-9]{64}$/.test(text);

function invitation(name, raw) {
    try {
        name = name.trim();
        const data = JSON.parse(raw);
        if (/^[\p{L}\p{N} _.-]{1,30}$/u.test(name)
            && Object.keys(data).length === 2 && hash(data.token_hash)
            && typeof data.catalog === 'string' && /^[0-9a-f]{32}$/.test(data.catalog)) {
            return {name, catalog:data.catalog, token_hash:data.token_hash};
        }
    } catch { /* Never echo malformed pairing data or include it in errors. */ }
}

function secureLink(value) {
    try {
        const address = new URL(value);
        if (address.protocol === 'https:' && !address.username && !address.password) return address;
    } catch { /* Only HTTPS references are shown. */ }
}

function renderPairing(ui, devices, mutate, notice) {
    const {el, confirmButton, controlLabel} = ui;
    const card = el('section');
    card.append(el('h3', '书目协作'));
    if (devices.length) {
        for (const device of devices) {
            card.append(el('strong', device.name), el('p', '仅可按书名查询指定书目。可在对话中说「用另一台 Mac 查书目《书名》」。'));
            if (knownId(device.id)) card.append(confirmButton('撤销配对', '撤销这台设备的书目权限？',
                '后续查询将停止，已派发的读取可能已发生。再次使用需要新的邀请。',
                () => mutate('peers/' + device.id, 'DELETE')));
        }
    } else {
        const name = el('input'), invite = el('textarea');
        name.maxLength = 30;
        name.placeholder = '例如 书房 Mac';
        name.autocomplete = invite.autocomplete = 'off';
        invite.spellcheck = false;
        invite.maxLength = 300;
        card.append(el('p', '在另一台 Mac 选择书目，运行以下命令并粘贴生成的邀请。'),
            el('code', 'python -m fairy.peer_books --pair 书目.json'));
        controlLabel('设备名称', name, card);
        controlLabel('配对邀请', invite, card, {rows:3, help:'仅粘贴公开邀请，请勿粘贴本地配置或访问令牌。'});
        card.append(confirmButton('配对书目', '允许这台 Mac 查询指定书目？',
            '查询时将书名发送给这台设备，取回版本和书号。可随时撤销配对。', async () => {
                const pair = invitation(name.value, invite.value);
                invite.value = '';
                if (pair) return mutate('peers', 'POST', pair);
                notice.textContent = '请核对设备名称，粘贴仅含 catalog 和 token_hash 的公开邀请。';
                ui.closeDialog();
                return false;
            }, 'primary'));
    }
    return card;
}

function renderInstallation(ui, item, mutate) {
    const {el, confirmButton} = ui;
    const {status, revision, id, scope, candidate} = item;
    const card = el('div', undefined, 'resource-install');
    if (!Object.hasOwn(installStates, status) || !knownId(id) || !Number.isSafeInteger(revision) || revision < 1) {
        card.append(el('p', '当前记录需要重新核实。'));
        return card;
    }
    card.append(el('strong', 'FFmpeg · ' + installStates[status]));
    if (['uninstalled','denied','revoked'].includes(status)) return card;
    if (status === 'failed') {
        card.append(el('p', '未通过校验，请检查预设来源、校验值和试运行结果。'));
        return card;
    }
    const valid = secureLink(candidate?.url) && hash(candidate.sha256) && typeof scope === 'string' && scope.trim();
    const submit = action => mutate('installation/' + id, 'POST', {revision, action});
    const actions = el('div', undefined, 'button-row');
    if (valid) {
        const source = el('details');
        source.append(el('summary', '核对来源与 SHA-256'), el('code', candidate.url), el('code', candidate.sha256));
        card.append(el('p', scope), source);
    }
    if (Object.hasOwn(transitions, status)) {
        const expiry = new Date(item.expires);
        if (valid && expiry.getTime() > Date.now()) {
            const [action, label] = transitions[status];
            card.append(el('small', '有效期至 ' + expiry.toLocaleString('zh-CN')));
            actions.append(confirmButton(label, '确认仅这一步？',
                scope + ' 本次来源 ' + candidate.url + '，SHA-256 为 ' + candidate.sha256,
                () => submit(action), 'primary'));
        } else card.append(el('p', '来源或有效期无法确认，请拒绝并重新提议。'));
    }
    const remove = status === 'verified';
    actions.append(confirmButton(remove ? '卸载副本' : '拒绝并清理', '移除这份工具？',
        '清理 Fairy 私有目录中这份工具的文件，其他软件和个人视频保留。',
        () => submit(remove ? 'uninstall' : 'deny')));
    card.append(actions);
    return card;
}

function toolsPanel(ui, data, mutate, signal) {
    const {el, button} = ui;
    const card = el('section'), results = el('ul');
    card.append(el('h3', '本机工具'));
    for (const line of [...data.tools, ...data.skills]) card.append(el('p', line));
    const actions = el('div', undefined, 'button-row');
    actions.append(button('查询公开资料', async () => {
        if (signal.aborted) return false;
        results.replaceChildren(el('li', '正在查询 FFmpeg 公开资料…'));
        try {
            const response = await ui.api('resources/research', 'POST', {}, signal);
            if (signal.aborted) return false;
            const rows = [];
            for (const item of response.results.slice(0, 5)) {
                const url = secureLink(item.url);
                if (!url) continue;
                const row = el('li'), link = el('a', item.title || url.hostname);
                link.href = url.href;
                link.target = '_blank';
                link.rel = 'noreferrer noopener';
                row.append(link, el('small', ' · ' + url.hostname));
                rows.push(row);
            }
            results.replaceChildren(...(rows.length ? rows : [el('li', '未找到可显示的资料。')]));
        } catch {
            if (!signal.aborted) results.replaceChildren(el('li', '资料查询暂不可用。'));
        }
        return false;
    }, 'secondary'));
    if (!data.installations.some(item => !['uninstalled','denied','revoked','failed'].includes(item.status))) {
        actions.append(button('拟定安装方案', () => mutate('installation', 'POST', {}), 'secondary'));
    }
    card.append(el('p', '公开查询仅搜索 FFmpeg 资料。安装方案只使用预设来源，下载、安装和试用分别确认。'),
        actions, results);
    for (const item of data.installations) card.append(renderInstallation(ui, item, mutate));
    return card;
}

function show(ui, body, signal) {
    const {el, api, button} = ui;
    const desk = el('section', undefined, 'resource-desk');
    const heading = el('div', undefined, 'awareness-heading');
    const notice = el('p'), summary = el('strong', '正在核对资源…');
    const cards = el('div', undefined, 'resource-cards');
    notice.setAttribute('role', 'status');
    body.append(desk, heading, notice, cards);
    const active = () => !signal.aborted && body.isConnected;
    const note = text => el('p', text, 'muted');
    // Keep takeover responsive even if a device or an installation is slow.
    async function readDesktop() {
        try {
            const state = await api('home/desktop', 'GET', undefined, signal);
            if (active()) {
                desk.replaceChildren();
                desktopPanel({ui:{...ui, viewSignal:signal}, home:desk, note}, state);
            }
        } catch {
            if (active()) desk.replaceChildren(note('无法核对 Mac 桌面状态。'), button('重新读取桌面', readDesktop));
        }
    }
    void readDesktop();

    let writing = false, epoch = 0;
    async function update() {
        if (!active() || writing) return false;
        const request = ++epoch;
        const current = () => request === epoch && active();
        async function mutate(path, method, payload) {
            if (!current() || writing) return false;
            writing = true;
            try {
                const result = await api('resources/' + path, method, payload);
                if (current()) notice.textContent = result?.status === 'failed' ? '工具验证失败。' : '已收到处理回执。';
            } catch (error) {
                if (current()) notice.textContent = /pinned_adapter_required/.test(error.message)
                    ? '还没有预设下载来源和 SHA-256，未创建安装方案。'
                    : '本次操作未获确认，请核对状态。未自动重试。';
            } finally {
                writing = false;
                if (current()) {
                    if (path !== 'installation') ui.closeDialog();
                    await update();
                }
            }
            return false;
        }
        try {
            const data = await api('resources', 'GET', undefined, signal);
            if (current()) {
                summary.textContent = data.summary;
                cards.replaceChildren(toolsPanel(ui, data, mutate, signal), renderPairing(ui, data.devices, mutate, notice));
            }
        } catch {
            if (current()) {
                summary.textContent = '无法核对工具和协作设备，请检查主人授权。';
                cards.replaceChildren();
            }
        }
        return false;
    }
    heading.append(summary, button('刷新资源', update, 'secondary'));
    void update();
}

export function renderResources(ui, root) {
    privatePanel(ui, root, 'Mac 桌面、工具与协作', show);
}

function privatePanel(ui, root, title, render, first = false) {
    const panel = ui.el('details', undefined, 'panel mind-resources');
    const body = ui.el('div');
    panel.append(ui.el('summary', title), body);
    if (first) root.prepend(panel);
    else root.append(panel);
    let active;
    function stop() {
        active?.abort();
        body.replaceChildren();
    }
    const observer = new root.ownerDocument.defaultView.MutationObserver(() => {
        if (root.hidden) {
            panel.open = false;
            stop();
        }
    });
    observer.observe(root, {attributes:true, attributeFilter:['hidden']});
    ui.viewSignal.addEventListener('abort', () => {
        observer.disconnect();
        stop();
    }, {once:true});
    panel.ontoggle = () => {
        stop();
        if (!root.hidden && panel.open && !ui.viewSignal.aborted) {
            active = new AbortController();
            render(ui, body, active.signal);
        }
    };
    return panel;
}

export function renderFileOrganization(ui, root, locate) {
    const panel = privatePanel(ui, root, '识海文件', (_, body, signal) => fileList(ui, body, signal, locate), true);
    panel.classList.add('file-browser');
    const close = () => {
        panel.open = false;
        panel.ontoggle();
    };
    const doc = root.ownerDocument;
    doc.addEventListener('visibilitychange', () => {
        if (doc.hidden) close();
    }, {signal:ui.viewSignal});
    doc.defaultView.addEventListener?.('pagehide', close, {signal:ui.viewSignal});
}
