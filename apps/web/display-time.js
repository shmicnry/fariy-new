// Build the displayed calendar day in the selected zone. Keep protocol timestamps untouched.
export function calendarParts(value, zone) {
    const date = new Date(value);
    if (!Number.isFinite(+date)) return null;
    const options = {year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',
        second:'2-digit',hourCycle:'h23',timeZone:zone || undefined};
    try {
        return Object.fromEntries(new Intl.DateTimeFormat('en-GB', options)
            .formatToParts(date).map(p => [p.type,p.value]));
    } catch (error) {
        if (zone && error instanceof RangeError) return calendarParts(date);
        throw error;
    }
}

export function displayTime(value, {short=false, zone, seconds=false, clock=false}={}) {
    const p = calendarParts(value,zone);
    if (!p) return '';
    const prefix = clock ? '' : (short && calendarParts(Date.now(),zone).year === p.year ? '' : p.year+'/')
        + p.month+'/'+p.day+' ';
    return prefix + p.hour+':'+p.minute + (seconds ? ':'+p.second : '');
}

export function displayDates(text) {
    if (typeof text !== 'string') return text;
    return text.replace(/`[^`]*`|https?:\/\/[^\s]+|(?<![0-9A-Za-z])(?:([0-9]{4})年)?([0-9]{1,2})月([0-9]{1,2})日|(?<![0-9A-Za-z])([0-9]{4})-([0-9]{2})-([0-9]{2})(?![0-9A-Za-z])/g,
        (raw,y,m,d,year,month,day) => {
            m ||= month; d ||= day; y ||= year;
            if (!(m >= 1 && m <= 12 && d >= 1 && d <= 31)) return raw;
            return (y ? y+'/' : '') + m.padStart(2,'0') + '/' + d.padStart(2,'0');
        });
}
