// Server-authoritative play. Scrubbing a replay never issues a move.
const names = {human: '你', fairy: 'Fairy', rival: '晚霞'};
const players = {duel: ['你', 'Fairy'], watch: ['Fairy', '晚霞']};
const modes = {duel: '双人对弈', watch: '自动对局'};
const result = match => match.status === 'cancelled' ? '已结束' :
    match.winner === 'draw' ? '和棋' : match.winner ? names[match.winner] + '获胜' : '进行中';
const messages = {
    home_disabled: '居家活动已停止，棋局不会继续。',
    home_machine_changed: '后端设备已更换，请重新核对居家权限。',
    home_activity_denied: '请在居家设置中允许玩游戏。',
    match_column_full: '这一列已经落满，请换一列。',
    match_active: '已有一局正在进行，请先继续或结束它。',
    match_over: '这局已经结束，请刷新棋局。',
    revision_conflict: '其他页面刚刚落子了，请刷新棋局。',
    match_wrong_turn: '落子顺序已变，请刷新棋局。'
};

export async function matchPanel({ui, section, bar, note}) {
    const {api, el, button} = ui;
    const area = section('潮汐四连');
    const root = el('div', undefined, 'tide-match');
    const alert = el('p', undefined, 'tide-alert');
    alert.setAttribute('role', 'alert');
    const archive = el('select');
    archive.setAttribute('aria-label', '最近的棋局');
    const title = el('strong');
    const legend = el('div', undefined, 'tide-legend');
    const field = el('div', undefined, 'tide-field');
    const board = el('div', undefined, 'tide-board');
    const display = el('div', undefined, 'tide-display');
    const controls = el('div');
    const tools = el('div', undefined, 'tide-tools');
    const stats = el('div', undefined, 'tide-stats');
    stats.setAttribute('role', 'status');
    stats.setAttribute('aria-live', 'polite');
    board.setAttribute('role', 'group');
    board.setAttribute('aria-label', '潮汐四连棋盘，七列六行');
    field.append(legend, board);
    display.append(field, tools);
    root.append(title, alert, display, archive);
    area.append(root);

    let current, recent = [], step = 0, busy = false, loaded = false;
    let playing = false, replay = false, fast = false, timer, generation = 0;
    const active = () => current?.status === 'active';
    const visible = () => area.open && area.isConnected && !document.hidden;
    const pause = () => {
        clearTimeout(timer);
        generation++;
        playing = false;
        replay = false;
    };
    const report = error => {
        pause();
        const code = Object.keys(messages).find(key => String(error.message).includes(key));
        alert.textContent = messages[code] || '暂时无法核对棋局。请刷新棋局确认最后一手。';
    };
    const action = (label, fn, variant = 'secondary') => {
        const b = button(label, async () => {
            await fn();
            return false;
        }, variant);
        b.disabled = busy;
        return b;
    };

    // Keep column buttons in place so an input device can focus a column between turns.
    const columns = Array.from({length: 7}, (_, index) => {
        const column = index + 1;
        const b = el('button', undefined, 'tide-column');
        b.type = 'button';
        b.setAttribute('aria-label', '落子到第 ' + column + ' 列');
        b.append(el('span', column, 'tide-index'));
        const cells = Array.from({length: 6}, () => el('span', undefined, 'tide-cell'));
        b.append(...cells);
        b.onclick = () => send('turn', {column});
        board.append(b);
        return {b, cells: cells.reverse()};
    });

    function paint(animate = false) {
        const moves = current?.moves || [];
        const pair = players[current?.mode || 'duel'];
        const live = active();
        const human = live && current.turn === 'human';
        const last = moves[step - 1];
        const full = step === moves.length;
        const state = !current ? '挑一方入局' : !live ? (!full || replay ? '回放中' : result(current)) :
            busy ? '正在核对棋局' : human ? '轮到你了' : playing ? names[current.turn] + ' 正在看棋' : '对局已暂停';
        title.textContent = state;
        legend.replaceChildren(...pair.map((name, i) => {
            const badge = el('span', name);
            badge.prepend(el('i', undefined, 'tide-stone tide-side-' + (i + 1)));
            return badge;
        }));
        legend.append(el('span', '第 ' + step + ' 手', 'tide-count'));
        const cells = Array.from({length: 7}, () => Array(6).fill(null));
        for (const move of moves.slice(0, step)) cells[move.column - 1][move.row - 1] = move;
        columns.forEach(({b, cells: slots}, x) => {
            b.disabled = busy || !human || !!cells[x][5];
            const stack = cells[x].filter(Boolean).map(m => names[m.actor]).join('、');
            b.setAttribute('aria-description', stack ? '从底到顶为' + stack : '空列');
            slots.forEach((slot, y) => {
                const move = cells[x][y];
                slot.replaceChildren();
                if (!move) return;
                const stone = el('i', undefined, 'tide-stone tide-side-' + move.side);
                if (last === move) {
                    stone.classList.add('tide-latest');
                    if (animate) {
                    stone.style.setProperty('--drop', (y - 6) * 120 + '%');
                        stone.classList.add('tide-drop');
                    }
                }
                if (full && current.line.some(([cx, cy]) => cx === x + 1 && cy === y + 1)) {
                    stone.classList.add('tide-winner');
                }
                slot.append(stone);
            });
        });
        const commentary = last ? names[last.actor] + ' · 第 ' + last.column + ' 列，第 ' + last.row + ' 行' :
            '从上方选一列，棋子会落到最下方的空位。';
        stats.replaceChildren(el('strong', commentary), el('p', last?.reason || '横、竖或斜向先连成四子的一方获胜。'));
        const buttons = [];
        const playingElsewhere = recent.find(m => m.status === 'active' && m.id !== current?.id);
        if (live) {
            if (!human) {
                buttons.push(action(playing ? '暂停对局' : '继续对局', () => {
                    playing = !playing;
                    paint();
                    schedule();
                }, 'primary'));
                if (current.mode === 'watch') buttons.push(action(fast ? '恢复原速' : '三倍速', () => {
                    fast = !fast;
                    paint();
                    schedule();
                }));
                if (!playing) buttons.push(action('单走一步', () => send('turn')));
            }
            buttons.push(action('结束本局', () => send('stop')));
        } else if (playingElsewhere) {
            buttons.push(action('回到进行中的棋局', () => load(playingElsewhere.id), 'primary'));
        } else {
            buttons.push(action('与 Fairy 对弈', () => send('start', {mode:'duel'}), 'primary'),
                action('观看自动对局', () => send('start', {mode:'watch'})));
        }
        buttons.push(action('刷新棋局', () => load()));
        controls.replaceChildren(bar(...buttons));
        tools.replaceChildren(stats, controls);
        if (live || !current) {
            tools.append(note('对弈时你先手，观战时 Fairy 对阵晚霞。合上棋盘或离开此页会暂停自动落子。'));
        } else if (moves.length) {
            const seek = n => {
                pause();
                step = Math.max(0, Math.min(n, moves.length));
                paint();
            };
            const play = action(replay ? '暂停回放' : '回放棋局', () => {
                if (replay) pause();
                else {
                    if (full) step = 0;
                    replay = true;
                    schedule();
                }
                paint();
            });
            const previous = action('上一步', () => seek(step - 1));
            const next = action('下一步', () => seek(step + 1));
            previous.disabled = !step || busy;
            next.disabled = full || busy;
            tools.append(bar(play, previous, next, action('看终局', () => seek(moves.length))));
            if (current.review) {
                const at = current.review.turning_point;
                tools.append(el('strong', '赛后复盘'), el('p', current.review.lesson),
                    action('看关键手 · 第 ' + at + ' 手', () => seek(at)));
            }
        }
        if (alert.textContent) tools.prepend(alert);
        archive.hidden = recent.length < 2;
        archive.disabled = busy;
    }

    function schedule() {
        clearTimeout(timer);
        if (!(replay || playing)) return;
        timer = setTimeout(() => {
            if (!visible()) {
                pause();
                if (area.isConnected) paint();
            } else if (replay) {
                step++;
                if (step >= current.moves.length) pause();
                paint(true);
                schedule();
            } else if (playing) send('turn');
        }, replay ? 850 : (fast && current.mode === 'watch' ? 340 : 1020));
    }

    function choose(match) {
        current = match;
        step = current?.moves.length || 0;
        archive.replaceChildren(...recent.map(m => {
            const date = new Date(m.created_at);
            const stamp = (date.getMonth() + 1) + '/' + date.getDate() + ' ' + date.toLocaleTimeString('zh-CN');
            return new Option(stamp + ' · ' + modes[m.mode] + ' · ' + result(m), m.id, false, m.id === current?.id);
        }));
    }
    async function load(id) {
        if (busy) return;
        pause();
        busy = true;
        alert.textContent = '';
        paint();
        try {
            recent = (await api('home/matches')).matches;
            const selected = id || recent.find(m => m.status === 'active')?.id || recent[0]?.id;
            choose(selected ? await api('home/matches/' + selected) : null);
            loaded = true;
        } catch (e) {
            report(e);
        } finally {
            busy = false;
            paint();
        }
    }
    async function send(op, args = {}) {
        if (busy || !visible()) return;
        const start = op === 'start';
        const auto = start || playing || !!args.column;
        pause();
        const turn = generation;
        if (start) fast = false;
        busy = true;
        alert.textContent = '';
        columns.forEach(({b}) => { b.disabled = true; });
        controls.querySelectorAll('button').forEach(b => { b.disabled = true; });
        archive.disabled = true;
        let animate = false;
        try {
            const path = start ? '' : '/' + current.id + '/' + op;
            const match = await api('home/matches' + path, 'POST', start ? args : {revision: current.revision, ...args});
            recent = [match, ...recent.filter(m => m.id !== match.id)].slice(0, 12);
            choose(match);
            animate = op === 'turn';
            playing = auto && turn === generation && visible() && active() && match.turn !== 'human';
        } catch (e) {
            report(e);
        } finally {
            busy = false;
            paint(animate);
            schedule();
        }
    }
    archive.onchange = () => load(archive.value);
    area.addEventListener('toggle', () => {
        if (!area.open) {
            pause();
            paint();
        } else if (!loaded) load();
    });
    if (area.open) await load();
}
