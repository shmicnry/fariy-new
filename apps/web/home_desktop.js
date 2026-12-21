import {displayTime} from './display-time.js';
const planStates = {
    awaiting_approval: '待批准', queued: '排队中', running: '执行中', paused: '已暂停',
    completed: '已完成', cancelled: '已取消', blocked: '待协助', unknown: '结果待核实', failed: '执行失败'
};

function desktopPlan({plan, paused, stage, running}) {
    const {steps, completed, status} = plan || {};
    if (!Array.isArray(steps) || !steps.length || steps.length > 8
        || !steps.every(step => typeof step === 'string' && step.trim())
        || !Number.isInteger(completed) || completed < 0 || completed > steps.length
        || (status === 'completed' && completed !== steps.length)
        || typeof status !== 'string' || !Object.hasOwn(planStates, status)) return;
    const interrupted = status === 'running' && (paused || stage === 'stopping');
    const preparing = status === 'running' && !running && !interrupted;
    const label = interrupted ? (paused ? planStates.paused : '正在停止') :
        preparing ? '准备启动' : planStates[status];
    const current = status === 'running' && running && !interrupted ? completed : -1;
    return {steps, completed, current, preparing, title: `操作计划 · ${label} · 已完成 ${completed}/${steps.length} 步`};
}

function windowEvidence({enabled, paused, running, stage, plan, evidence}) {
    if (enabled !== true || paused !== false || running !== false || stage !== 'idle'
        || plan.status !== 'completed' || evidence?.source !== 'window_verification') return '';
    const {checks, rereads, switches, documents} = evidence;
    if (![checks, rereads, switches, documents].every(Number.isInteger)
        || checks < 1 || checks > 32 || rereads < 0 || rereads > checks
        || switches < 0 || switches > 12 || documents < 0 || documents > 4) return '';
    const counts = '窗口核验 ' + checks + ' 次 · 切换窗口 ' + switches + ' 次 · 文档副本 ' + documents + ' 份。';
    return rereads > 0 ? counts + '重新读取成功 ' + rereads + ' 次，未重复执行操作。' : counts;
}

function observation(vision) {
    if (!Number.isInteger(vision?.samples) || vision.samples < 1 || vision.samples > (vision.watch === true ? 6 : vision.rechecked === true ? 4 : 3)
        || typeof vision.stable !== 'boolean' || typeof vision.summary !== 'string' || !vision.summary.trim()) return '';
    return '目标窗口 · 采样 ' + vision.samples + ' 次 · ' +
        (vision.stable ? '画面特征已确认' : '画面特征尚未确认') + ' · ' + vision.summary;
}

export function desktopPanel({ui, home, note}, initial) {
    const {api, el, button, viewSignal} = ui;
    if (viewSignal.aborted) return;
    let state, timer, reading, writing = false, stopped = false, generation = 0;
    const valid = data => typeof data?.paused === 'boolean' && Number.isSafeInteger(data.revision)
        && data.revision >= (state?.revision ?? 0);
    if (!valid(initial)) {
        home.append(note('暂时读不到 Mac 桌面接管状态。'));
        return;
    }
    const doc = home.ownerDocument, view = doc.defaultView;
    const row = el('div', undefined, 'home-day');
    const heading = el('strong'), summary = el('span'), progress = el('progress'), actions = el('div');
    const hint = '接管后，Fairy 将暂停桌面操作。解除接管不会重做之前的任务。';
    const notice = note(hint), checkpoint = note('');
    progress.setAttribute('aria-label', '桌面操作进度');
    summary.setAttribute('role', 'status');
    notice.setAttribute('role', 'status');
    const pause = button('我来接管', () => change(true));
    const resume = button('解除接管', () => change(false), 'secondary');
    row.append(heading, summary, progress, actions);
    const planTitle = el('p'), steps = el('ol'), evidence = note(''), vision = note('');
    planTitle.setAttribute('role', 'status');
    steps.setAttribute('aria-label', 'Mac 桌面操作步骤');
    evidence.setAttribute('role', 'status');
    vision.setAttribute('role', 'status');
    const examples = el('details', undefined, 'record-disclosure');
    examples.append(el('summary', '怎样让 Fairy 操作 Mac？'),
        note('在手机或网页对话里说「在 Mac 上先打开计算器，再打开预览」或「在 Mac 上观察抖音画面」。'),
        note('新版桥接也支持「在 Mac 上连续观察抖音画面」和「在 Mac 上标出计算器的等号」。标出按钮不会点击它。'),
        note('请到「求助与授权」核对步骤，批准后才会执行。想暂停时可以说「我来接管 Mac」。'));
    home.append(row, planTitle, steps, evidence, vision, checkpoint, notice, examples);

    const visible = () => !stopped && home.isConnected && !home.hidden && !doc.hidden;
    const observer = new view.MutationObserver(visibility);
    let previousPlan = '';
    function details(plan, sample, attention, proof = '') {
        evidence.hidden = !proof;
        if (evidence.textContent !== proof) evidence.textContent = proof;
        const time = new Date(attention?.observed_at);
        const available = attention?.source === 'mac_window' && typeof attention.summary === 'string'
            && Number.isFinite(time.getTime()) && !summary.textContent.includes(attention.summary);
        checkpoint.hidden = !available;
        checkpoint.textContent = available ? attention.summary + ' · ' + displayTime(time) : '';
        // Keep unchanged steps in place for screen readers across polls.
        const key = JSON.stringify(plan);
        if (key !== previousPlan) {
            previousPlan = key;
            planTitle.hidden = steps.hidden = !plan;
            planTitle.textContent = plan?.title || '';
            steps.replaceChildren();
            plan?.steps.forEach((step, index) => {
                const current = index === plan.current;
                const prefix = index < plan.completed ? '已完成 · ' : current ? '执行中 · ' : '';
                const item = el('li', prefix + step);
                if (current) item.setAttribute('aria-current', 'step');
                steps.append(item);
            });
        }
        const text = observation(sample);
        vision.hidden = !text;
        if (vision.textContent !== text) vision.textContent = text;
    }
    function render(next) {
        if (!valid(next)) throw Error('invalid_desktop_status');
        const plan = desktopPlan(next);
        const status = next.paused ? '由你接管' : next.stage === 'stopping' ? '正在停止' : next.running ? '正在操作' :
            plan?.preparing ? '准备启动' :
            next.enabled ? '空闲' : '居家桌面未启用';
        heading.textContent = 'Mac 桌面 · ' + status;
        if (summary.textContent !== next.summary) summary.textContent = next.summary;
        progress.hidden = next.paused || next.stage === 'stopping' || !next.running || !next.total;
        if (!progress.hidden) {
            progress.max = next.total;
            progress.value = next.completed;
        }
        if (visible()) details(plan, next.vision, next.attention, plan && windowEvidence(next));
        else details();
        if (state?.paused !== next.paused) actions.replaceChildren(next.paused ? resume : pause);
        state = {paused: next.paused, revision: next.revision, running: next.running || plan?.preparing};
    }
    function cancelRead() {
        view.clearTimeout(timer);
        reading?.abort();
        reading = null;
    }
    function stop() {
        stopped = true;
        cancelRead();
        details();
        observer.disconnect();
        doc.removeEventListener('visibilitychange', visibility);
    }
    function failed(error, message) {
        details();
        if (/^(401|403) /.test(error.message)) {
            stop();
            actions.replaceChildren();
            heading.textContent = 'Mac 桌面';
            summary.textContent = '';
            progress.hidden = true;
            notice.textContent = '登录或授权失效，已停止刷新。请重新登录主人账号。';
        } else notice.textContent = message;
    }
    function schedule() {
        if (visible()) timer = view.setTimeout(read, state.running ? 1500 : 5000);
    }
    async function read(message = hint) {
        if (!visible() || reading || writing) return;
        const request = new AbortController();
        reading = request;
        try {
            const data = await api('home/desktop', 'GET', undefined, request.signal);
            if (request !== reading || !visible()) return;
            render(data);
            if (notice.textContent !== message) notice.textContent = message;
        } catch (error) {
            if (request === reading && visible()) failed(error, '无法读取最新桌面状态，稍后会自动重试。');
        } finally {
            if (request === reading) {
                reading = null;
                schedule();
            }
        }
    }
    async function change(paused) {
        if (!visible() || writing || state.paused === paused) return false;
        // Takeover must not queue behind a slow status read, or be overwritten by its reply.
        cancelRead();
        writing = true;
        const current = generation;
        let confirmed = false, message;
        try {
            const path = paused ? 'home/desktop/pause' : 'home/desktop/resume';
            const data = await api(path, 'POST', {revision: state.revision});
            if (current === generation && visible()) {
                render(data);
                notice.textContent = hint;
                confirmed = true;
            }
        } catch (error) {
            if (current === generation && visible()) {
                message = /^409 /.test(error.message) ? '状态已变更，请核对最新结果。'
                    : '上次请求未获确认，请核对接管状态。';
                failed(error, message);
            }
        } finally {
            writing = false;
            if (confirmed) schedule();
            else void read(message);
        }
        return false;
    }
    function visibility() {
        if (!home.isConnected) return stop();
        if (visible()) {
            view.clearTimeout(timer);
            void read();
        } else {
            ++generation;
            cancelRead();
            details();
        }
    }
    render(initial);
    observer.observe(home, {attributes: true, attributeFilter: ['hidden']});
    doc.addEventListener('visibilitychange', visibility);
    viewSignal.addEventListener('abort', stop, {once: true});
    schedule();
}
