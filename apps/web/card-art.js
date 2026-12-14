// Use the same wall time as the text even when the viewer is travelling.
function calendarParts(date, timeZone) {
    if (timeZone) {
        try {
            const format = new Intl.DateTimeFormat('zh-CN', {timeZone, day:'numeric', hour:'numeric', minute:'numeric', hourCycle:'h23'});
            return Object.fromEntries(format.formatToParts(date).map(part => [part.type, Number(part.value)]));
        } catch { /* Older cards can have an unrecognised time zone. */ }
    }
    return {day:date.getDate(), hour:date.getHours(), minute:date.getMinutes()};
}

// The drawing is decorative. All dates, statuses and actions are also shown as text.
export function cardGraphic(doc, card, state, now = Date.now()) {
    const shape = (tag, attributes) => {
        const node = doc.createElementNS('http://www.w3.org/2000/svg', tag);
        for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
        return node;
    };
    const svg = shape('svg', {
        viewBox:'0 0 72 60', width:72, height:60, 'aria-hidden':'true', focusable:'false',
        class:'card-art art-' + card.subtype, fill:'none', stroke:'currentColor',
        'stroke-linecap':'round', 'stroke-linejoin':'round', 'stroke-width':2,
    });
    const path = (d, cls = '') => svg.append(shape('path', {d, class:cls}));
    const circle = (cx, cy, r, cls = '') => svg.append(shape('circle', {cx, cy, r, class:cls}));
    const date = Date.parse(card.remind_at);
    const closed = ['completed', 'cancelled', 'rejected', 'expired', 'approved'].includes(state);
    circle(35, 30, 26, 'art-wash');
    if (card.subtype === 'note') {
        path('M16 10H44L54 20V49Q54 52 51 52H16Q13 52 13 49V13Q13 10 16 10Z', 'art-paper');
        path('M44 10V20H54');
        const length = Array.from(card.text || card.title || '').length;
        for (let i = 0; i < 3; i++) {
            const width = 9 + (length * (i + 1) + 7 * i) % (19 - 4 * i);
            path('M21 ' + (24 + 8 * i) + 'h' + width, 'art-line');
        }
        path('M40 48L42 40L58 24L64 30L48 46Z', 'art-paper');
        path('M42 40L48 46L40 48Z M55 27L58 24L64 30L61 33Z', 'art-fill');
    } else if (card.subtype === 'todo') {
        svg.append(shape('rect', {x:13, y:12, width:40, height:40, rx:5, class:'art-paper'}));
        svg.append(shape('rect', {x:25, y:7, width:16, height:10, rx:4, class:'art-paper'}));
        path('M20 25L22 27L26 22M20 35L22 37L26 32');
        path('M32 25H44M32 35H38M21 44H34', 'art-line');
        circle(52, 41, 12, 'art-paper');
        if (state === 'completed') path('M46 41L50 45L58 36');
        else if (state === 'cancelled') path('M48 37L56 45M48 45L56 37');
        else path('M52 35V41L57 44');
    } else if (card.subtype === 'reminder') {
        path('M12 17Q15 4 27 8L23 13L15 20ZM45 8Q57 4 60 17L57 20L49 13Z', 'art-paper');
        path('M24 46L19 52M48 46L53 52');
        circle(36, 30, 20, 'art-paper');
        const clock = calendarParts(new Date(Number.isFinite(date) ? date : now), card.timezone);
        for (const [length, degrees] of [[9, clock.hour * 30 + clock.minute / 2], [13, clock.minute * 6]]) {
            svg.append(shape('line', {x1:36, y1:30, x2:36, y2:30 - length,
                transform:'rotate(' + degrees + ' 36 30)', 'stroke-width':2.5}));
        }
        circle(36, 30, 2, 'art-fill');
    } else if (card.subtype === 'anniversary') {
        svg.append(shape('rect', {x:11, y:12, width:49, height:38, rx:6, class:'art-paper'}));
        path('M12 23H59M23 7V17M47 7V17');
        const day = shape('text', {x:30, y:43, 'text-anchor':'middle', 'font-size':19, 'font-weight':700, class:'art-fill'});
        day.textContent = Number.isFinite(date) ? String(calendarParts(new Date(date), card.timezone).day) : '·';
        svg.append(day);
        path('M53 53C50 50 40 45 43 38C45 34 50 34 53 39C56 34 62 34 64 38C67 45 56 51 53 53Z', 'art-fill');
    } else if (card.subtype === 'approval') {
        svg.append(shape('rect', {x:12, y:9, width:38, height:42, rx:4, class:'art-paper'}));
        path('M20 19H40M20 27H34M20 35H29', 'art-line');
        path('M50 21L64 27V36Q64 48 50 54Q36 48 36 36V27Z', 'art-paper');
        if (state === 'approved') path('M43 37L48 42L57 32');
        else if (state === 'rejected') path('M45 32L55 42M45 42L55 32');
        else if (state === 'expired') path('M44 37H56');
        else path('M50 31V38M50 43V44');
    }
    const start = Date.parse(card.created_at);
    const end = card.subtype === 'approval' ? Date.parse(card.expires_at) : date;
    if (card.subtype !== 'note' && !closed && state !== 'due' && start < end && now >= start && now < end) {
        const progress = Math.round(100 * (now - start) / (end - start));
        const gauge = shape('path', {d:'M14 57H58', pathLength:100, 'stroke-dasharray':'100 100',
            'stroke-dashoffset':100 - progress, 'stroke-width':2.5});
        path('M14 57H58', 'art-line');
        svg.append(gauge);
        // The browser advances the meter in discrete steps, without a polling loop.
        if (doc.defaultView?.matchMedia?.('(prefers-reduced-motion: no-preference)').matches) {
            gauge.animate?.([{strokeDashoffset:String(100 - progress)}, {strokeDashoffset:'0'}],
                {duration:end - now, easing:'steps(50)', fill:'forwards'});
        }
    }
    return svg;
}
