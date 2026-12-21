// Bucket by calendar day, including today. Local midnights may be 23 or 25 hours apart.
export function taskActivityDays(jobs, now = new Date()) {
    const end = now.getTime();
    const days = [];
    const calendar = new Map();
    for (let offset = 6; offset >= 0; offset--) {
        const date = new Date(now.getFullYear(), now.getMonth(), now.getDate() - offset);
        const day = {date, created: 0, completed: 0};
        days.push(day);
        calendar.set(date.toDateString(), day);
    }
    const count = (stamp, kind) => {
        if (!stamp) return;
        const time = Date.parse(stamp);
        if (!Number.isFinite(time) || time > end) return;
        const day = calendar.get(new Date(time).toDateString());
        if (day) day[kind]++;
    };
    for (const job of jobs) {
        count(job.created_at, 'created');
        if (job.status === 'completed') count(job.completed_at, 'completed');
    }
    return days;
}

const dayLabel = date => [date.getMonth()+1,date.getDate()].map(v => String(v).padStart(2,'0')).join('/');

export function createActivityChart(ui) {
    const {el} = ui;
    const element = el('section', undefined, 'activity-chart');
    element.setAttribute('aria-label', '近七天后台任务');
    const head = el('div', undefined, 'activity-chart-head');
    const legend = el('div', undefined, 'activity-chart-legend');
    head.append(el('h2', '近七天后台任务'), legend);
    const content = el('div', undefined, 'activity-chart-content');
    const notice = el('p', '正在读取任务记录…', 'activity-chart-notice');
    element.append(head, content, notice);

    const update = (jobs, {stale = false} = {}) => {
        content.replaceChildren();
        legend.replaceChildren();
        if (!Array.isArray(jobs)) {
            notice.textContent = '任务记录暂不可用。';
            notice.hidden = false;
            return;
        }
        const days = taskActivityDays(jobs);
        const peak = Math.max(...days.flatMap(day => [day.created, day.completed]));
        if (!peak) {
            notice.textContent = stale ? '上次读取的记录中，近七天没有创建或完成的任务。' : '近七天没有创建或完成的后台任务。';
            notice.hidden = false;
            return;
        }
        for (const [kind, label] of [['created', '创建'], ['completed', '完成']]) {
            const total = days.reduce((sum, day) => sum + day[kind], 0);
            const entry = el('span', label + ' ' + total);
            entry.dataset.series = kind;
            legend.append(entry);
        }
        const plot = el('ol', undefined, 'activity-chart-plot');
        plot.setAttribute('aria-label', '每日任务数量');
        for (const day of days) {
            const bucket = el('li');
            const bars = el('div', undefined, 'activity-chart-bars');
            bars.setAttribute('aria-hidden', 'true');
            for (const kind of ['created', 'completed']) {
                const bar = el('div', undefined, 'activity-chart-bar');
                bar.dataset.series = kind;
                bar.style.height = (100 * day[kind] / peak) + '%';
                if (day[kind]) bar.append(el('span', String(day[kind])));
                bars.append(bar);
            }
            const label = dayLabel(day.date);
            const description = label + '，创建 ' + day.created + ' 项，完成 ' + day.completed + ' 项';
            bucket.title = description;
            const caption = el('span', label, 'activity-chart-day');
            caption.setAttribute('aria-hidden', 'true');
            bucket.append(el('span', description, 'visually-hidden'), bars, caption);
            plot.append(bucket);
        }
        content.append(plot);
        notice.textContent = stale ? '任务读取失败，图中显示上次取得的记录。' : '';
        notice.hidden = !stale;
    };
    return {element, update};
}
