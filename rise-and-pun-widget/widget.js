// Rise and pun: tap I'm up! each morning and the sun tells you a joke. Keeps a day streak, points and a rank.
const FULL = { maxWidth: "infinity", maxHeight: "infinity" };
const system = ({ ground = { light: "#FFFFFF", dark: "#1F1F1F" }, well = { light: "#F4F4F4", dark: "#2C2C2C" }, ink = { light: "#1A1A1A", dark: "#EFEFEF" }, gray = { light: "#1A1A1AB3", dark: "#EFEFEFB3" }, accent = ink, muted = { light: "#1A1A1A9E", dark: "#EFEFEF8C" } } = {}) => {
  const t = (s, font, weight, o = {}) => Text(String(s), { font, weight, color: ink, lineLimit: 1, ...o }), pill = (label, color, { icon, font = 15, ...o }) => HStack({ spacing: 6, clip: "capsule", ...o }, icon ? Icon(icon, { font: 17, weight: "semibold", color }) : null, t(label, font, "semibold", { color, padding: { trailing: icon ? 4 : 0 } }));
  return { ground, well, ink, gray, accent, muted, t, second: (s, font = 15, o = {}) => t(s, font, "regular", { color: gray, ...o }),
    main: (label, action, args, o = {}) => Button({ action, args }, pill(label, ground, { height: 40, padding: { horizontal: 16 }, background: ink, ...o })),
    quiet: (label, action, args, o = {}) => Button({ action, args }, pill(label, ink, { height: 32, padding: { horizontal: 12 }, border: { color: { color: ink, opacity: 0.2 }, width: 1 }, ...o })),
    round: (icon, label, action, args, o = {}) => Button({ action, args }, Icon(icon, { label, font: 17, color: gray, width: 32, height: 32, ...o })),
    tile: (name, o = {}) => Icon(name, { font: 20, color: accent, width: 36, height: 36, background: well, cornerRadius: 12, ...o }),
    hero: (label, value, font = 34, o = {}) => VStack({ align: "leading", spacing: 2 }, t(label, 15, "regular", { color: gray }), t(value, font, "bold", { contentTransition: "numericText", accentable: true, ...o })),
    pair: (title, line, font = 15, o = {}) => VStack({ align: "leading", spacing: font > 13 ? 6 : 4, maxWidth: "infinity", frameAlign: "leading" }, t(title, font, "semibold", o), line ? t(line, font, "regular", { color: gray, ...o }) : null),
    chip: (value, font = 15, o = {}) => t(value, font, "bold", { color: ground, background: accent, cornerRadius: 10, height: 36, padding: { horizontal: 8 }, ...o }),
    box: (o, ...kids) => VStack({ align: "leading", spacing: 6, padding: 12, background: well, cornerRadius: 16, ...o }, kids),
    root: { containerBackground: { linear: [ground, ground] }, tint: accent, color: ink, lineGap: 3, padding: 4, ...FULL } }; };

const DAY = 86400000;
const dayAt = (year, month, day) => Date.UTC(year, month - 1, day) / DAY;
const FORMATS = new Map(), formatOf = (locale, options) => { const key = locale + JSON.stringify(options); if (!FORMATS.has(key)) FORMATS.set(key, new Intl.DateTimeFormat(locale, options)); return FORMATS.get(key); };
const dayOf = (when, zone) => {
  if (typeof when === "string" && /^\d{4}-\d{2}-\d{2}([T ][\d:.]+)?$/.test(when)) return dayAt(+when.slice(0, 4), +when.slice(5, 7), +when.slice(8, 10));
  if (typeof when === "number" && Math.abs(when) < 1e7) return when;
  const date = new Date(typeof when === "number" && when >= 1e9 && when < 4e9 ? when * 1000 : when ?? NaN), p = {};
  if (isNaN(date)) return NaN;
  for (const { type, value } of formatOf("en-US", { timeZone: zone, year: "numeric", month: "numeric", day: "numeric" }).formatToParts(date)) p[type] = +value;
  return dayAt(p.year, p.month, p.day);
};
const partsOf = day => { const d = new Date(day * DAY); return { year: d.getUTCFullYear(), month: d.getUTCMonth() + 1, n: d.getUTCDate(), weekday: d.getUTCDay() }; };
const sayDay = (day, locale, options = { weekday: "short", month: "short", day: "numeric" }) => formatOf(locale, { ...options, timeZone: "UTC" }).format(new Date(day * DAY));
const count = (n, one, many = one + "s") => n + " " + (+n === 1 ? one : many);
const daysFrom = (first, n) => Array.from({ length: n }, (_, i) => first + i);
const midnights = (now, n = 3) => Array.from({ length: n }, (_, i) => { const d = new Date(now); return { at: new Date(d.getFullYear(), d.getMonth(), d.getDate() + i + 1).getTime() + 1000, state: {} }; });

const P = (light, dark) => ({ light, dark }), LEFT = { maxWidth: "infinity", frameAlign: "leading" }, WIDE = { maxWidth: "infinity" };
const out = (margin, node) => VStack({ margin }, node), LOW = { horizontal: -4, bottom: -4 }, G = n => Spacer({ minLength: n, maxHeight: n });
const S = system({ ground: P("#FFCA5F", "#1E2550"), well: P("#FFE39E", "#2C3670"), ink: P("#2A1600", "#FFF1D6"), gray: P("#2A1600B3", "#FFF1D6B3"), muted: P("#2A16009E", "#FFF1D68C"), accent: P("#A8320E", "#FF9B6B") });
const { t, second, main, quiet, round, box, root, ink, muted, accent, well } = S;
const SUNFILL = P("#FF7A2E", "#FFC24A");
const WAKE = 7 * 60;   // the wake-up time that earns the on-time bonus: 7:00
const RANKS = [["Snoozer", 0], ["Yawner", 50], ["Early riser", 150], ["Rooster", 350], ["Dawn patrol", 700], ["Sunrise legend", 1200]];
const JAR = [["Why was the broom late?", "It over-swept."], ["Why did the coffee file a police report?", "It got mugged."], ["What do you call a sad cup of coffee?", "Depresso."],
  ["Why did the bicycle fall over?", "It was two-tired."], ["What do you call a sleeping dinosaur?", "A dino-snore."], ["What do you call a sleeping bull?", "A bulldozer."],
  ["Why is the sun so smart?", "It has thousands of degrees."], ["Why did the sun go to school?", "To get a little brighter."], ["Why did the coffee taste like dirt?", "It was ground this morning."],
  ["What's a bed's favourite music?", "Sheet music."], ["Why don't eggs tell each other jokes?", "They'd crack each other up."], ["How do you make an egg roll?", "You push it."],
  ["What do you call a fake noodle?", "An impasta."], ["Why did the banana go to the doctor?", "It wasn't peeling well."], ["What did the ocean say to the beach?", "Nothing, it just waved."],
  ["What does a cloud wear under its raincoat?", "Thunderwear."], ["Why does a rooster watch TV?", "For the hen-tertainment."], ["What do you call a bear with no teeth?", "A gummy bear."],
  ["How do you organise a space party?", "You planet."], ["Why did the tomato blush?", "It saw the salad dressing."], ["What do you call a cow in an earthquake?", "A milkshake."],
  ["Why don't skeletons fight each other?", "They don't have the guts."], ["Why can't you trust an atom?", "They make up everything."], ["What do you call a broken can opener?", "A can't opener."],
  ["Why did the cereal go to therapy?", "It was feeling flaky."], ["Why do bees have sticky hair?", "They use honeycombs."], ["What kind of shoes do frogs wear?", "Open-toad sandals."]];

const minsOf = (now, zone) => { const p = {}; for (const { type, value } of formatOf("en-US", { timeZone: zone, hour: "numeric", minute: "numeric", hourCycle: "h23" }).formatToParts(new Date(now))) p[type] = +value; return (p.hour % 24) * 60 + p.minute; };
const hourly = ctx => (ctx.units?.hours ? { hourCycle: ctx.units.hours === 24 ? "h23" : "h12" } : {});
const clock = (ms, ctx) => formatOf(ctx.locale, { hour: "numeric", minute: "2-digit", timeZone: ctx.timeZone, ...hourly(ctx) }).format(new Date(ms));
const wakeText = ctx => formatOf(ctx.locale, { hour: "numeric", minute: "2-digit", timeZone: "UTC", ...hourly(ctx) }).format(new Date(Date.UTC(2000, 0, 1, 0, WAKE)));
const ptsOf = e => (e.p || 0) + (e.r ? 2 : 0);

function info(ctx) {
  const s = ctx.state, d = dayOf(ctx.now, ctx.timeZone), e = s.log[d], prev = s.log[d - 1], keys = Object.keys(s.log);
  const run = e ? e.s : prev ? prev.s : 0;
  const total = (s.old?.pts || 0) + keys.reduce((a, k) => a + ptsOf(s.log[k]), 0);
  let ri = 0; RANKS.forEach((r, k) => { if (total >= r[1]) ri = k; });
  const extra = s.extra && s.extra.d === d ? s.extra : null, n = extra ? extra.n : 0;
  const joke = extra ? extra.j : e ? e.j || JAR[d % JAR.length] : null;
  const shown = !!joke && ((s.rev && s.rev.d === d && s.rev.n === n) || (!extra && !!e?.r));
  return { d, e, run, total, rank: RANKS[ri][0], offer: 20 + Math.min(20, run * 2), joke, extra, shown };
}

async function newJoke(ctx) {
  const s = ctx.state, d = dayOf(ctx.now, ctx.timeZone);
  if (!s.asks || s.asks.d !== d) s.asks = { d, n: 0 };
  const seen = Object.values(s.log).map(e => e.j).concat(s.extra ? [s.extra.j] : []).filter(Boolean);
  if (s.asks.n < 20) {
    s.asks.n++;
    try {
      const said = await claude.ask("Write one original, clean, family-friendly joke for someone who just woke up on a " + sayDay(d, "en-US", { weekday: "long" }) + " morning. Puns and wordplay are welcome; mornings, coffee, breakfast, sleep or the sun make good topics.\nThe setup must be at most 45 characters and the punchline at most 28 characters.\n" +
        (seen.length ? "Do not repeat or closely resemble these jokes:\n" + seen.map(j => "- " + j[0] + " / " + j[1]).join("\n") + "\n" : "") + 'Reply with only JSON: {"setup": "...", "punchline": "..."}',
        { system: "You write very short, clean jokes for a morning widget. Reply with JSON only.", maxTokens: 200 });
      const v = JSON.parse(String(said).match(/\{[\s\S]*\}/)[0]), a = String(v.setup || "").trim(), b = String(v.punchline || "").trim();
      if (a && b && a.length <= 48 && b.length <= 30) return [a, b];
    } catch (err) {}
  }
  const used = new Set(seen.map(j => j[0])), pool = JAR.filter(j => !used.has(j[0])), list = pool.length ? pool : JAR;
  return list[(d * 7 + (s.extra?.n || 0) * 3 + Object.keys(s.log).length) % list.length].slice();
}

function prune(s, d) {
  for (const k of Object.keys(s.log)) {
    const e = s.log[k];
    if (+k < d - 60) { s.old.pts += ptsOf(e); s.old.best = Math.max(s.old.best, e.s || 0); delete s.log[k]; }
    else if (+k < d - 6) delete e.j;
  }
}

const sun = (font, up) => Icon(up ? "sun" : "sun-horizon", { font, style: "duotone", color: ink, fill: SUNFILL, label: up ? "Sun up" : "Sun still asleep" });
const mainBtn = (i, o = {}) => !i.e ? main("I'm up!", "wake", undefined, { icon: "sun", ...WIDE, ...o })
  : !i.shown ? main("Tell me", "reveal", undefined, { icon: "chat-circle-dots", ...WIDE, ...o })
  : main("New joke", "more", undefined, { icon: "shuffle", ...WIDE, ...o });
const canRate = i => i.shown && !i.extra;
const chosen = (i, r) => i.e?.r === r;

widget = {
  layout: 2,
  initialState: { log: {}, old: { pts: 0, best: 0 }, rev: null, extra: null, asks: null },
  refreshMinutes: 720,
  actions: {
    async wake(ctx) {
      const s = ctx.state, d = dayOf(ctx.now, ctx.timeZone);
      if (s.log[d]) return;
      const diff = minsOf(ctx.now, ctx.timeZone) - WAKE, prev = s.log[d - 1], run = (prev ? prev.s || 1 : 0) + 1;
      const b = [10, diff <= 0 ? 10 : diff <= 30 ? 5 : 0, Math.min(20, (run - 1) * 2)];
      s.log[d] = { a: ctx.now, b, p: b[0] + b[1] + b[2], s: run, r: null };
      s.extra = null; s.rev = null;
      s.log[d].j = await newJoke(ctx);
      prune(s, d);
    },
    reveal(ctx) { const i = info(ctx); ctx.state.rev = { d: i.d, n: i.extra ? i.extra.n : 0 }; },
    rate(ctx, args) { const e = ctx.state.log[dayOf(ctx.now, ctx.timeZone)]; if (e) e.r = args?.r === "groan" ? "groan" : "laugh"; },
    async more(ctx) {
      const s = ctx.state, d = dayOf(ctx.now, ctx.timeZone);
      if (!s.log[d]) return;
      const n = (s.extra && s.extra.d === d ? s.extra.n : 0) + 1, j = await newJoke(ctx);
      s.extra = { d, n, j }; s.rev = null;
    },
  },
  timeline(ctx) {
    const d = new Date(ctx.now), at = h => { const x = new Date(d.getFullYear(), d.getMonth(), d.getDate(), h); if (x.getTime() <= ctx.now) x.setDate(x.getDate() + 1); return x.getTime(); };
    return [...midnights(ctx.now), { at: at(6), state: {} }, { at: at(10), state: {} }].sort((a, b) => a.at - b.at);
  },
  relevantNow(ctx) { const m = minsOf(ctx.now, ctx.timeZone); return !ctx.state.log[dayOf(ctx.now, ctx.timeZone)] && m >= WAKE - 60 && m < WAKE + 180; },
  leftOut: { small: ["rate"] },
  render(ctx) {
    const f = ctx.family, s = ctx.state, i = info(ctx), up = !!i.e, days = count(i.run, "day"), col = { ...root, design: "rounded", align: "leading", spacing: 0 };
    const streakNum = (font, o = {}) => t(days, font, "bold", { minScale: 0.6, contentTransition: "numericText", accentable: true, ...o });
    if (f === "small") {
      const top = !up ? VStack({ align: "leading", spacing: 0, ...LEFT }, HStack({ spacing: 8, ...LEFT }, second("Streak", 15), Spacer(), sun(28, false)), streakNum(28))
        : !i.shown ? t(i.joke[0], 13, "semibold", { lineLimit: 4, ...LEFT })
        : t(i.joke[1], 17, "bold", { color: accent, lineLimit: 3, ...LEFT, accentable: true });
      return VStack(col, top, Spacer({ minLength: 8 }), out(LOW, mainBtn(i, { height: 36, icon: i.shown ? undefined : i.e ? "chat-circle-dots" : "sun" })));
    }
    const face = (r, icon) => round(chosen(i, r) ? "check-circle" : icon, (r === "laugh" ? "Ha!" : "Groan") + (chosen(i, r) ? ", chosen" : ""), "rate", { r }, chosen(i, r) ? { style: "fill", color: ink } : {});
    if (f === "medium") {
      const left = VStack({ align: "leading", spacing: 0, width: 90, maxHeight: "infinity" }, second("Streak", 15), streakNum(28), Spacer(), sun(48, up));
      const right = !up ? [t(i.rank, 17, "semibold"), second(count(i.total, "point"), 15, { padding: { top: 6 } }), second("Up by " + wakeText(ctx) + ": +" + i.offer, 13, { padding: { top: 6 } })]
        : !i.shown ? [t(i.joke[0], 15, "semibold", { lineLimit: 3, ...LEFT })]
        : [second(i.joke[0], 13, { lineLimit: 2, ...LEFT }), t(i.joke[1], 15, "bold", { color: accent, lineLimit: 2, ...LEFT, padding: { top: 4 } })];
      const btns = HStack({ spacing: 8 }, mainBtn(i, { height: 36, icon: undefined }), canRate(i) ? [face("laugh", "smiley"), face("groan", "smiley-sad")] : null);
      return HStack({ ...root, design: "rounded", align: "top", spacing: 16 }, left, VStack({ align: "leading", spacing: 0, ...FULL }, right, Spacer({ minLength: 8 }), out({ trailing: -4, bottom: -4 }, btns)));
    }
    const hero = HStack({ spacing: 12, ...LEFT }, sun(48, up), VStack({ align: "leading", spacing: 2 }, second("Streak", 15), streakNum(34)));
    const said = !up ? [t("A joke is waiting", 17, "semibold"), second("Up by " + wakeText(ctx) + " for +" + i.offer + " points", 15, { lineLimit: 2, ...LEFT })]
      : [t(i.joke[0], 15, "semibold", { lineLimit: 2, ...LEFT }), i.shown ? t(i.joke[1], 17, "bold", { color: accent, lineLimit: 2, ...LEFT }) : second("Punchline hidden", 15)];
    const bubble = box({ spacing: 6, height: 119, ...LEFT, margin: { horizontal: -4 } }, said);
    const rateBtn = (r, label, w) => quiet(label, "rate", { r }, chosen(i, r) ? { width: w, background: well, border: { color: ink, width: 2 }, label: "Chosen" } : { width: w, label: "Not chosen" });
    const btns = out({ horizontal: -4 }, HStack({ spacing: 8, ...LEFT }, mainBtn(i), canRate(i) ? [rateBtn("laugh", "Ha!", 60), rateBtn("groan", "Groan", 80)] : null));
    const week = (n, h) => VStack({ align: "leading", spacing: 6, ...LEFT },
      HStack({ spacing: 8, ...LEFT }, second(n === 7 ? "Last 7 days" : "Last 4 weeks", 13), Spacer(), t(count(i.total, "point") + " · " + i.rank, 13, "semibold")),
      Dots({ data: daysFrom(i.d - n + 1, n).map(x => (s.log[x] ? 1 : 0)), columns: 7, gap: 0.3, color: accent, today: n - 1, height: h, frameAlign: "leading", label: count(daysFrom(i.d - n + 1, n).filter(x => s.log[x]).length, "morning") + " up in the last " + n + " days" }));
    const b = i.e?.b, parts = [["Getting up", b ? b[0] : 10, !!b], [up ? "Up at " + clock(i.e.a, ctx) : "Up by " + wakeText(ctx), b ? b[1] : 10, !!b && b[1] > 0], ["Streak bonus", b ? b[2] : Math.min(20, i.run * 2), !!b && b[2] > 0], ["Reacting to the joke", 2, !!i.e?.r]];
    const sheet = VStack({ align: "leading", spacing: 6, ...LEFT }, t(up ? "Today · " + count(ptsOf(i.e), "point") : "Points on offer", 15, "semibold"),
      parts.map(([label, v, got]) => HStack({ spacing: 8, ...LEFT }, second(label, 15), Spacer(), t("+" + v, 15, got ? "semibold" : "regular", { color: got ? ink : muted, monospacedDigit: true }))));
    if (f === "extraWide") return HStack({ ...root, design: "rounded", align: "top", spacing: 32 },
      VStack({ align: "leading", spacing: 0, ...FULL }, hero, G(12), bubble, Spacer({ minLength: 12 }), btns),
      VStack({ align: "leading", spacing: 0, ...FULL }, week(28, 96), Spacer({ minLength: 16 }), sheet));
    if (f === "extraLarge") return VStack(col, hero, G(12), bubble, G(12), btns, G(16), week(28, 96), Spacer({ minLength: 16 }), sheet);
    return VStack(col, hero, G(12), bubble, G(12), btns, Spacer({ minLength: 16 }), week(7, 24));
  },
  extraWide: ctx => widget.render(ctx),
  lockScreen: {
    circular: ctx => { const i = info(ctx); return VStack({ spacing: 0 }, Icon(i.e ? "sun" : "sun-horizon", { font: 20, label: i.e ? "Up today" : "Not up yet" }), Text(String(i.run), { font: 20, weight: "bold", lineLimit: 1, minScale: 0.6 })); },
    rectangular: ctx => { const i = info(ctx); return VStack({ align: "leading", spacing: 0, ...LEFT },
      Text(i.run + "-day streak", { font: 15, weight: "semibold", lineLimit: 1, minScale: 0.6 }),
      Text(i.e ? "Up at " + clock(i.e.a, ctx) : "Joke waiting", { font: 15, lineLimit: 1 }),
      Text(count(i.total, "point"), { font: 15, color: "secondary", lineLimit: 1, minScale: 0.6 })); },
    inline: ctx => { const i = info(ctx); return Text("Streak " + i.run + " · " + (i.e ? "up " + clock(i.e.a, ctx) : "joke ready")); },
  },
};
