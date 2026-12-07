/* STI War Room — frontend (vanilla, no build step) */
(() => {
  "use strict";

  const $ = (s, el = document) => el.querySelector(s);
  const thread = $("#thread");
  const scroller = $("#scroll");
  const input = $("#input");
  const sendBtn = $("#sendBtn");
  const form = $("#composer");
  const group = $("#targetGroup");
  const toastEl = $("#toast");
  const fileInput = $("#fileInput");
  const attachBtn = $("#attachBtn");
  const stagedList = $("#stagedList");
  const uploadAlert = $("#uploadAlert");
  const chatDropArea = $("#chatDropArea");
  const filesCountMobile = $("#filesCountMobile");

  const ALLOWED_EXTS = new Set([".pdf", ".docx", ".pptx", ".xlsx", ".csv", ".txt", ".md", ".markdown", ".png", ".jpg", ".jpeg", ".webp"]);

  const PEOPLE = {
    user: { name: "אני", initial: '<svg viewBox="0 0 24 24" width="55%" height="55%" fill="currentColor" aria-hidden="true"><circle cx="12" cy="8" r="4.2"/><path d="M3.5 21a8.5 8.5 0 0 1 17 0z"/></svg>' },
    dana: { name: "דנה", initial: "ד", role: "יועצת HR והתנהגות ארגונית", fem: true },
    alon: { name: "אלון", initial: "א", role: "מנטור לניהול פרויקטים", fem: false },
    noa: { name: "נועה", initial: "נ", role: "אסטרטגית מיתוג ושיווק", fem: true },
    lior: { name: "ליאור", initial: "ל", role: "מעצבת ויזואלית ומותג", fem: true },
  };
  const AGENT_KEYS = ["dana", "alon", "noa", "lior"];
  const g = (who, fem, masc) => (PEOPLE[who] && PEOPLE[who].fem ? fem : masc);
  const PROVIDER_LABEL = { gemini: "Gemini", claude: "Claude", mock: "Mock" };

  const state = {
    messages: [],
    files: [],
    staged: [],        // file objects ready to attach to the next message
    uploadingNames: [],
    maxMb: 25,
    agents: {},
    knowledge: {},
    busy: false,
    target: "",
    lastDay: null,
    typing: new Map(),
    speaking: new Map(), // agent -> phase, drives the seat glow at the meeting table
    pendingDeleteId: null,
  };

  /* ------------------------------------------------------------ utils */
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const timeFmt = new Intl.DateTimeFormat("he-IL", { hour: "2-digit", minute: "2-digit" });
  const dayFmt = new Intl.DateTimeFormat("he-IL", { weekday: "long", day: "numeric", month: "long" });
  function dayLabel(d) {
    const today = new Date(); const y = new Date(); y.setDate(today.getDate() - 1);
    if (d.toDateString() === today.toDateString()) return "היום";
    if (d.toDateString() === y.toDateString()) return "אתמול";
    return dayFmt.format(d);
  }
  function fmtBytes(n) {
    if (!Number.isFinite(n) || n < 1024) return `${n || 0} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
    return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  }
  let toastTimer;
  function toast(msg) {
    toastEl.textContent = msg; toastEl.classList.add("show");
    clearTimeout(toastTimer); toastTimer = setTimeout(() => toastEl.classList.remove("show"), 4200);
  }
  function showComposerAlert(kind, msg) {
    if (!msg) { uploadAlert.hidden = true; uploadAlert.innerHTML = ""; return; }
    uploadAlert.className = `composer-alert ${kind}`;
    uploadAlert.innerHTML = `<span>${esc(msg)}</span><button type="button" aria-label="סגירת הודעה">✕</button>`;
    uploadAlert.hidden = false;
    uploadAlert.querySelector("button").addEventListener("click", () => { uploadAlert.hidden = true; });
  }
  const nearBottom = () => scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 160;
  const toBottom = (force) => { if (force || nearBottom()) requestAnimationFrame(() => { scroller.scrollTop = scroller.scrollHeight; }); };

  /* ------------------------------------------------------------ tiny safe markdown */
  const dirOf = (s) => (/[\u0590-\u05FF]/.test(s) ? "rtl" : (/[A-Za-z]/.test(s) ? "ltr" : "auto"));
  function inline(s) {
    s = esc(s);
    const codes = [];
    s = s.replace(/`([^`]+)`/g, (_, c) => { codes.push(c); return `\u0000${codes.length - 1}\u0000`; });
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
         .replace(/__([^_]+)__/g, "<strong>$1</strong>")
         .replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?:;]|$)/g, "$1<em>$2</em>")
         .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    return s.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${codes[+i]}</code>`);
  }
  function markdown(src) {
    const lines = String(src).replace(/\r\n?/g, "\n").split("\n");
    let html = "", i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (/^\s*```/.test(line)) {
        const buf = []; i++;
        while (i < lines.length && !/^\s*```/.test(lines[i])) buf.push(lines[i++]);
        i++; html += `<pre><code>${esc(buf.join("\n"))}</code></pre>`; continue;
      }
      if (/^\s*$/.test(line)) { i++; continue; }
      if (/^\s*(---|\*\*\*)\s*$/.test(line)) { html += "<hr>"; i++; continue; }
      const h = line.match(/^\s*#{1,6}\s+(.*)$/);
      if (h) { html += `<h4 dir="${dirOf(h[1])}">${inline(h[1])}</h4>`; i++; continue; }
      if (/^\s*>/.test(line)) {
        const buf = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ""));
        const joined = buf.join(" ");
        html += `<blockquote dir="${dirOf(joined)}">${inline(joined)}</blockquote>`; continue;
      }
      if (/^\s*\|/.test(line)) {
        const rows = [];
        while (i < lines.length && /^\s*\|/.test(lines[i])) {
          const cells = lines[i].trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
          if (!cells.every((c) => /^:?-{2,}:?$/.test(c) || c === "")) rows.push(cells);
          i++;
        }
        if (rows.length) {
          const [head, ...bodyRows] = rows;
          html += `<div class="md-table-wrap"><table class="md-table"><thead><tr>${head.map((c) => `<th dir="${dirOf(c)}">${inline(c)}</th>`).join("")}</tr></thead>` +
            `<tbody>${bodyRows.map((r) => `<tr>${head.map((_, ci) => `<td dir="${dirOf(r[ci] || "")}">${inline(r[ci] || "")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
        }
        continue;
      }
      const ul = /^\s*[-*•]\s+/, ol = /^\s*\d+[.)]\s+/;
      if (ul.test(line) || ol.test(line)) {
        const ordered = ol.test(line), re = ordered ? ol : ul, items = [];
        while (i < lines.length && (re.test(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && items.length))) {
          if (re.test(lines[i])) items.push(lines[i].replace(re, "")); else items[items.length - 1] += " " + lines[i].trim();
          i++;
        }
        const tag = ordered ? "ol" : "ul";
        const listDir = dirOf(items.join(" "));
        html += `<${tag} dir="${listDir}">${items.map((t) => `<li dir="${dirOf(t)}">${inline(t)}</li>`).join("")}</${tag}>`; continue;
      }
      const buf = [];
      while (i < lines.length && lines[i].trim() && !/^\s*([-*•]\s|\d+[.)]\s|#{1,6}\s|>|```|\|)/.test(lines[i])) buf.push(lines[i++]);
      const joined = buf.join("\n");
      html += `<p dir="${dirOf(joined)}">${buf.map(inline).join("<br>")}</p>`;
    }
    return html;
  }

  /* ------------------------------------------------------------ rendering */
  const ICON = {
    reply: '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="transform:scaleX(-1)"><path d="M9 17 4 12l5-5"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></svg>',
    info: '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 8h.01M11 12h1v5h1"/></svg>',
    alert: '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M12 3 2 21h20L12 3z"/><path d="M12 10v4M12 17h.01"/></svg>',
    book: '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5v14z"/><path d="M4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5"/></svg>',
    file: '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/></svg>',
    clip: '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>',
    plus: '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>',
    trash: '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/></svg>',
    x: '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>',
  };
  const avatar = (who) => `<span class="avatar avatar-${who}" aria-hidden="true">${PEOPLE[who].initial}</span>`;

  function renderEmpty() {
    thread.innerHTML = `
      <div class="empty" id="empty">
        <div class="empty-art">${avatar("dana")}${avatar("alon")}${avatar("user")}${avatar("noa")}${avatar("lior")}</div>
        <h2>הישיבה מתחילה</h2>
        <p>כל הודעה או קובץ שתניחו על השולחן מגיעים לכל הצוות: דנה, אלון, נועה וליאור. כל אחד עונה מהזווית שלו, ואחר כך כל אחד יכול להוסיף תגובה קצרה אחת לחבר צוות. כדי לפנות רק לאחד מהם (כולל קובץ פרטי עבורו), לחצו על הכיסא שלו או התחילו ב-‎@דנה‎, ‎@אלון‎, ‎@נועה‎ או ‎@ליאור‎.</p>
        <div class="suggestions">
          <button type="button" class="suggestion" data-q="הפרויקט שלנו מאחר בשבועיים והצוות שחוק. מה עושים קודם?">הפרויקט שלנו מאחר בשבועיים והצוות שחוק. מה עושים קודם?<span class="who">לכולם</span></button>
          <button type="button" class="suggestion" data-q="@דנה איך מגבירים מוטיבציה בצוות בלי תקציב לבונוסים?">איך מגבירים מוטיבציה בצוות בלי תקציב לבונוסים?<span class="who">לדנה</span></button>
          <button type="button" class="suggestion" data-q="@אלון איך בונים ניהול סיכונים לפרויקט חדש?">איך בונים ניהול סיכונים לפרויקט חדש?<span class="who">לאלון</span></button>
          <button type="button" class="suggestion" data-q="@נועה איך ממצבים מוצר חדש מול קהל שכבר מכיר פתרונות קיימים?">איך ממצבים מוצר חדש מול קהל שכבר מכיר פתרונות קיימים?<span class="who">לנועה</span></button>
          <button type="button" class="suggestion" data-q="@ליאור צירפתי שקף – מה לא עובד בו לפי ספר המותג?">צירפתי שקף – מה לא עובד בו לפי ספר המותג?<span class="who">לליאור</span></button>
        </div>
      </div>`;
    thread.querySelectorAll(".suggestion").forEach((b) => b.addEventListener("click", () => {
      input.value = b.dataset.q; syncTargetFromText(); autosize(); updateSend(); input.focus();
    }));
  }

  function renderAttachmentsUnderMessage(m) {
    if (!m.attachments || !m.attachments.length) return "";
    const chips = m.attachments.map((att) => {
      const rawUrl = `/api/files/${encodeURIComponent(att.id)}/raw`;
      const lead = att.kind === "image"
        ? `<img class="att-chip-thumb" src="${rawUrl}" alt="" loading="lazy" />`
        : ICON.file;
      let meta = "";
      if (att.status === "error") meta = `<span class="att-chip-meta">לא נקרא</span>`;
      else if (att.is_chunked) meta = `<span class="att-chip-meta"><bdi class="tnum">${att.chunk_count}</bdi> קטעים</span>`;
      else if (att.ocr_used) meta = `<span class="att-chip-meta">OCR</span>`;
      return `
        <span class="att-chip ${att.status === "error" ? "att-err" : ""}" title="${esc(att.note || att.name)}">
          ${lead}
          <a class="att-chip-name" href="${rawUrl}" target="_blank" rel="noopener noreferrer"><bdi dir="ltr">${esc(att.name)}</bdi></a>
          ${meta}
          <button type="button" class="att-chip-remove" data-detach-msg="${m.id}" data-detach-file="${esc(att.id)}" aria-label="הסרת ${esc(att.name)} מההודעה" title="הסרה מההודעה">${ICON.x}</button>
        </span>`;
    }).join("");
    return `<div class="msg-attachments">${chips}</div>`;
  }

  function renderSources(m) {
    if (!m.sources || !m.sources.length) return "";
    const hasUpload = m.sources.some((s) => s.startsWith("upload:"));
    const hasCourse = m.sources.some((s) => !s.startsWith("upload:"));
    const titleText = hasUpload && hasCourse ? "מקורות:" : (hasUpload ? "קבצים ששימשו בתשובה:" : "מקורות מהקורס:");
    const items = m.sources.map((s) => {
      if (s.startsWith("upload:")) {
        const name = s.slice(7);
        return `<span class="chip chip-upload" title="${esc(name)}">${ICON.clip}${esc(name)}</span>`;
      }
      const label = s.includes(" · ") ? s : s.split("/").pop();
      return `<span class="chip" title="${esc(s)}">${ICON.file}${esc(label)}</span>`;
    }).join("");
    return `<div class="sources"><span class="sources-label">${ICON.book}${titleText}</span>${items}</div>`;
  }

  function msgInnerHTML(m) {
    const who = m.speaker;
    const p = PEOPLE[who] || { name: who, initial: "?" };
    const d = new Date(m.created_at);

    let tag = "";
    if (m.kind === "reaction") {
      const target = state.messages.find((x) => x.id === m.reply_to);
      const other = target && PEOPLE[target.speaker] ? ` ל${PEOPLE[target.speaker].name}` : "";
      tag = `<span class="msg-tag">${ICON.reply}${g(who, "מגיבה", "מגיב")}${other}</span>`;
    } else if (m.kind === "notice") {
      tag = `<span class="msg-tag">${ICON.info}הודעת מערכת</span>`;
    } else if (m.kind === "error") {
      tag = `<span class="msg-tag">${ICON.alert}שגיאה</span>`;
    } else if (who === "user" && m.targets && m.targets.length === 1 && PEOPLE[m.targets[0]]) {
      tag = `<span class="msg-tag">אל: ${PEOPLE[m.targets[0]].name} בלבד</span>`;
    }

    const body = who === "user"
      ? `<p dir="${dirOf(m.content)}">${esc(m.content).replace(/\n/g, "<br>")}</p>`
      : markdown(m.content);

    // "Ask X" shortcuts: continue the thread with this speaker (and, for a reaction, with the teammate it answered)
    let ask = "";
    if (AGENT_KEYS.includes(who) && (m.kind === "message" || m.kind === "reaction")) {
      const keys = [who];
      if (m.kind === "reaction") {
        const target = state.messages.find((x) => x.id === m.reply_to);
        if (target && AGENT_KEYS.includes(target.speaker) && target.speaker !== who) keys.push(target.speaker);
      }
      ask = `<div class="msg-ask-row">${keys.map((k) =>
        `<button type="button" class="msg-ask msg-ask-${k}" data-ask="${k}" title="פנייה ישירה ל${PEOPLE[k].name} בהמשך לשרשור">${ICON.reply}שאל/י את ${PEOPLE[k].name}</button>`).join("")}</div>`;
    }

    return `
      ${avatar(who)}
      <div>
        <div class="msg-head">
          <span class="msg-name">${p.name}</span>${tag}
          <time class="msg-time" datetime="${esc(m.created_at)}">${timeFmt.format(d)}</time>
        </div>
        <div class="msg-body">${body}</div>
        ${who === "user" ? renderAttachmentsUnderMessage(m) : renderSources(m)}
        ${ask}
      </div>`;
  }

  function msgEl(m) {
    const who = m.speaker;
    const d = new Date(m.created_at);
    const frag = document.createDocumentFragment();

    const day = d.toDateString();
    if (day !== state.lastDay) {
      state.lastDay = day;
      const sep = document.createElement("div");
      sep.className = "day-sep"; sep.textContent = dayLabel(d);
      frag.appendChild(sep);
    }

    const el = document.createElement("article");
    el.className = `msg msg-${who} msg-${m.kind}`;
    el.dataset.id = m.id;
    el.innerHTML = msgInnerHTML(m);
    frag.appendChild(el);
    return frag;
  }

  function appendMessage(m) {
    const empty = $("#empty"); if (empty) empty.remove();
    const firstTyping = thread.querySelector(".typing");
    thread.insertBefore(msgEl(m), firstTyping);
    toBottom(m.speaker === "user");
  }

  function renderAll() {
    state.lastDay = null;
    thread.innerHTML = "";
    if (!state.messages.length) return renderEmpty();
    const frag = document.createDocumentFragment();
    state.messages.forEach((m) => frag.appendChild(msgEl(m)));
    thread.appendChild(frag);
    toBottom(true);
  }

  /* typing indicators */
  function typingText(agent, phase) {
    if (phase === "searching") return "אלון מחפש בחומרי הקורס ובקבצים";
    if (phase === "reaction") return `${PEOPLE[agent].name} ${g(agent, "קוראת", "קורא")} את התשובות של הצוות`;
    return `${PEOPLE[agent].name} ${g(agent, "כותבת", "כותב")}`;
  }
  function setTyping(agent, phase) {
    let el = state.typing.get(agent);
    if (!el) {
      el = document.createElement("div");
      el.className = "typing"; el.setAttribute("aria-live", "off");
      state.typing.set(agent, el); thread.appendChild(el);
    }
    el.innerHTML = `${avatar(agent)}<span>${typingText(agent, phase)}</span><span class="dots" aria-hidden="true"><i></i><i></i><i></i></span>`;
    state.speaking.set(agent, phase); renderSeats();
    toBottom();
  }
  function clearTyping(agent) {
    const el = state.typing.get(agent); if (el) el.remove(); state.typing.delete(agent);
    if (state.speaking.delete(agent)) renderSeats();
  }

  /* ------------------------------------------------------------ meeting table: seats & papers */
  function seatStatus(key) {
    const k = state.knowledge || {};
    if (key === "dana") {
      const d = k.dana || {};
      return d.available ? ["ok", "סיכום הקורס נטען"] : ["warn", "חסר hr-summary.md – ידע כללי"];
    }
    if (key === "alon") {
      const a = k.alon || {};
      if (a.state === "indexing") return ["busy", "מאנדקס את חומרי הקורס…"];
      if (a.state === "error") return ["err", "שגיאה באינדוקס"];
      return a.available ? ["ok", `${a.file_count} קבצי קורס · ${a.chunks} קטעים`] : ["warn", "אין חומרי קורס – ידע כללי"];
    }
    if (key === "noa") {
      const n = k.noa || {};
      return n.available ? ["ok", "מדריכי מיתוג ו-brand.md נטענו"] : ["warn", "אין מדריכי מיתוג – ידע כללי"];
    }
    const l = k.lior || {}, dw = l.design_web || {};
    if (dw.state === "building") return ["busy", "בונה את design-web.md…"];
    if (dw.state === "error") return ["err", "בניית design-web.md נכשלה"];
    if (!(l.brand && l.brand.available)) return ["warn", "לא נמצא brand.md"];
    return dw.available ? [dw.warning ? "warn" : "ok", `brand.md · ${dw.sections} סעיפי עיצוב · ${dw.urls} מקורות`] : ["warn", "אין עדיין design-web.md"];
  }
  const PHASE_LABEL = {
    searching: () => "מחפש…",
    reply: (k) => g(k, "כותבת…", "כותב…"),
    reaction: (k) => g(k, "מגיבה…", "מגיב…"),
  };
  function renderSeats() {
    const stage = $("#stage"); if (!stage) return;
    const addressed = state.target;
    for (const key of AGENT_KEYS) {
      const slot = stage.querySelector(`.seat-slot[data-area="${key}"]`); if (!slot) continue;
      const p = PEOPLE[key];
      const [st, stText] = seatStatus(key);
      const phase = state.speaking.get(key);
      const cls = ["seat", `seat-${key}`];
      if (phase) cls.push("is-speaking");
      if (addressed === key) cls.push("is-addressed");
      else if (addressed) cls.push("is-muted");
      const bubble = phase ? `<span class="seat-bubble">${(PHASE_LABEL[phase] || PHASE_LABEL.reply)(key)}</span>` : "";
      const label = addressed === key
        ? `${p.name}, ${p.role}. ההודעה הבאה תישלח רק ${g(key, "אליה", "אליו")}. לחיצה נוספת מחזירה לכולם.`
        : `${p.name}, ${p.role}. ${stText}. לחיצה מפנה את ההודעה הבאה רק ${g(key, "אליה", "אליו")}.`;
      slot.innerHTML = `
        <button type="button" class="${cls.join(" ")}" data-seat="${key}" aria-pressed="${addressed === key}" aria-label="${esc(label)}" title="${esc(stText)}">
          ${bubble}
          ${avatar(key)}
          <span class="nameplate">
            <span class="nameplate-name"><span class="status-dot ${st}" aria-hidden="true"></span>${p.name}</span>
            <span class="nameplate-role">${p.role}</span>
          </span>
        </button>`;
    }
    const head = stage.querySelector('.seat-slot[data-area="user"]');
    if (head && !head.firstElementChild) {
      head.innerHTML = `
        <div class="seat seat-user" aria-label="אני, ראש השולחן">
          ${avatar("user")}
          <span class="nameplate"><span class="nameplate-name">אני</span><span class="nameplate-role">ראש השולחן</span></span>
        </div>`;
    }
  }
  function renderTablePapers() {
    const box = $("#tablePapers"); if (!box) return;
    const items = [...state.uploadingNames.map((n) => ({ name: n, uploading: true })), ...state.staged];
    const shown = items.slice(0, 3).map((f) =>
      `<span class="paper" title="${esc(f.name)}">${f.uploading ? "⏳" : ICON.file}<bdi dir="ltr">${esc(f.name)}</bdi></span>`).join("");
    const more = items.length > 3 ? `<span class="paper paper-more">+${items.length - 3}</span>` : "";
    box.innerHTML = shown + more;
  }
  function clearAllTyping() { [...state.typing.keys()].forEach(clearTyping); }

  /* ------------------------------------------------------------ roster & room files panel */
  function rosterHTML() {
    const k = state.knowledge, a = state.agents;
    const modelBadge = (key) => a[key] ? `<span class="badge" title="${esc(a[key].model)}">${PROVIDER_LABEL[a[key].provider] || esc(a[key].provider)} · ${esc(a[key].model)}</span>` : "";

    const d = k.dana || {};
    const danaStatus = d.available
      ? `<span class="status-dot ok"></span><span>סיכום הקורס נטען · <bdi class="tnum">${(d.chars || 0).toLocaleString("he-IL")}</bdi> תווים</span>`
      : `<span class="status-dot warn"></span><span>לא נמצא <bdi dir="ltr" class="mono">hr-summary.md</bdi> – עונה מידע כללי</span>`;

    const al = k.alon || {};
    let alonStatus;
    if (al.state === "indexing") alonStatus = `<span class="status-dot busy"></span><span>מאנדקס את חומרי הקורס…</span>`;
    else if (al.state === "error") alonStatus = `<span class="status-dot err"></span><span>שגיאה באינדוקס: ${esc(al.error || "")}</span>`;
    else if (al.available) alonStatus = `<span class="status-dot ok"></span><span><bdi class="tnum">${al.file_count}</bdi> קבצים · <bdi class="tnum">${al.chunks}</bdi> קטעים במאגר</span>`;
    else alonStatus = `<span class="status-dot warn"></span><span>התיקייה <bdi dir="ltr" class="mono">pm-udemy</bdi> ריקה – עונה מידע כללי</span>`;

    const files = (al.files || []).slice(0, 8).map((f) => `<li class="chip" title="${esc(f)}">${esc(f.split("/").pop())}</li>`).join("");
    const more = (al.files || []).length > 8 ? `<li class="badge">+${al.files.length - 8}</li>` : "";

    const brandLine = (b) => (b && b.available)
      ? `<span class="status-dot ok"></span><span>ספר מותג <bdi dir="ltr" class="mono">brand.md</bdi> נטען</span>`
      : `<span class="status-dot warn"></span><span>לא נמצא <bdi dir="ltr" class="mono">brand.md</bdi></span>`;

    const no = k.noa || {};
    const noaStatus = no.available
      ? `<span class="status-dot ok"></span><span>מדריכי מיתוג: <bdi class="tnum">${(no.files || []).length}</bdi> קבצים · <bdi class="tnum">${(no.chars || 0).toLocaleString("he-IL")}</bdi> תווים</span>`
      : `<span class="status-dot warn"></span><span>אין מדריכים ב-<bdi dir="ltr" class="mono">Branding</bdi> – עונה מידע כללי</span>`;

    const li = k.lior || {};
    const dw = li.design_web || {};
    let dwStatus;
    if (dw.state === "building") dwStatus = `<span class="status-dot busy"></span><span>בונה את <bdi dir="ltr" class="mono">design-web.md</bdi> (מחקר ברשת)…</span>`;
    else if (dw.state === "error") dwStatus = `<span class="status-dot err"></span><span>בניית design-web.md נכשלה: ${esc(dw.error || "")}</span>`;
    else if (dw.available) dwStatus = `<span class="status-dot ${dw.warning ? "warn" : "ok"}"></span><span title="${esc(dw.warning || "")}">ידע עיצובי: <bdi class="tnum">${dw.sections}</bdi> סעיפים · <bdi class="tnum">${dw.urls}</bdi> מקורות</span>`;
    else dwStatus = `<span class="status-dot warn"></span><span>עדיין אין <bdi dir="ltr" class="mono">design-web.md</bdi> – לחצו "עדכון מחקר עיצוב"</span>`;
    const lastCost = dw.last_cost_usd != null ? ` · עלות הבנייה האחרונה <bdi dir="ltr" class="tnum">${fmtUsd(dw.last_cost_usd)}</bdi>` : "";
    const researchBtn = `<div class="meta-line"><button type="button" class="btn btn-outline btn-xs" data-design-research ${dw.state === "building" ? "disabled" : ""}>${dw.state === "building" ? "המחקר רץ…" : "עדכון מחקר עיצוב"}</button><span class="muted-note">בתשלום (חיפוש ברשת)${lastCost}</span></div>`;

    const member = (key, lines) => `
      <section class="member">
        <div class="member-head">${avatar(key)}<div><p class="member-name" style="color:var(--${key})">${PEOPLE[key].name}</p><p class="member-role">${PEOPLE[key].role}</p></div></div>
        <div class="member-meta">
          ${lines}
          <div>${modelBadge(key)}</div>
        </div>
      </section>`;

    return `
      <p class="roster-title">בחדר עכשיו</p>
      ${member("dana", `<div class="meta-line">${danaStatus}</div>`)}
      ${member("alon", `<div class="meta-line">${alonStatus}</div>${files ? `<ul class="file-list" aria-label="קבצי הקורס">${files}${more}</ul>` : ""}`)}
      ${member("noa", `<div class="meta-line">${noaStatus}</div><div class="meta-line">${brandLine(no.brand)}</div>`)}
      ${member("lior", `<div class="meta-line">${brandLine(li.brand)}</div><div class="meta-line">${dwStatus}</div>${researchBtn}`)}
      <section class="member">
        <div class="member-head">${avatar("user")}<div><p class="member-name" style="color:var(--user)">אני</p><p class="member-role">מוביל/ה את הדיון</p></div></div>
      </section>`;
  }

  function scopeBadge(f) {
    const ag = f.allowed_agents || [];
    if (ag.length === 1 && PEOPLE[ag[0]]) return `<span class="scope-tag ${ag[0]}">ל${PEOPLE[ag[0]].name} בלבד</span>`;
    if (ag.length >= AGENT_KEYS.length) return `<span class="scope-tag">לכולם</span>`;
    if (ag.length >= 2) return `<span class="scope-tag">ל${ag.filter((a) => PEOPLE[a]).map((a) => PEOPLE[a].name).join(", ")}</span>`;
    return `<span class="scope-tag">זמין לצירוף</span>`;
  }

  function roomFilesHTML(inDialog = false) {
    const stagedIds = new Set(state.staged.map((s) => s.id));
    const count = state.files.length;
    const head = `
      <div class="room-files-head">
        <h3 class="room-files-title">
          <span>${inDialog ? "כל הקבצים שהועלו" : "קבצים בחדר"}</span>
          ${count ? `<span class="count-pill">${count}</span>` : ""}
        </h3>
        <button type="button" class="btn btn-ghost btn-xs" data-trigger-upload>
          ${ICON.plus}<span>העלאה</span>
        </button>
      </div>`;

    if (!count) {
      return `${head}<p class="room-files-empty">עדיין לא הועלו קבצים לחדר. צרפו קובץ מתיבת ההודעה או גררו אותו לכאן.</p>`;
    }

    const rows = state.files.map((f) => {
      const rawUrl = `/api/files/${encodeURIComponent(f.id)}/raw`;
      const extLabel = (f.ext || "").replace(/^\./, "").toUpperCase() || "FILE";
      const thumb = f.kind === "image"
        ? `<span class="room-file-thumb"><img src="${rawUrl}" alt="" loading="lazy" /></span>`
        : `<span class="room-file-thumb">${esc(extLabel.slice(0, 4))}</span>`;

      let statusTag = "";
      if (f.status === "error") statusTag = `<span class="scope-tag err" title="${esc(f.note || "")}">שגיאת קריאה</span>`;
      else if (f.is_chunked) statusTag = `<span class="scope-tag chunked" title="${esc(f.note || "")}"><bdi class="tnum">${f.chunk_count}</bdi> קטעים</span>`;
      else if (f.status === "partial") statusTag = `<span class="scope-tag warn" title="${esc(f.note || "")}">קריאה חלקית</span>`;
      else if (f.ocr_used) statusTag = `<span class="scope-tag" title="${esc(f.note || "")}">OCR</span>`;

      const isStaged = stagedIds.has(f.id);
      return `
        <li class="room-file-row">
          <div class="room-file-top">
            ${thumb}
            <div class="room-file-info">
              <p class="room-file-name"><a href="${rawUrl}" target="_blank" rel="noopener noreferrer" title="${esc(f.note || f.name)}"><bdi dir="ltr">${esc(f.name)}</bdi></a></p>
              <div class="room-file-sub">
                <bdi class="tnum" dir="ltr">${fmtBytes(f.size)}</bdi>
                ${scopeBadge(f)}
                ${statusTag}
              </div>
            </div>
          </div>
          <div class="room-file-actions">
            <button type="button" class="btn btn-xs btn-reattach ${isStaged ? "active" : ""}" data-reattach="${esc(f.id)}">
              ${ICON.clip}<span>${isStaged ? "מצורף להודעה" : "צרף להודעה"}</span>
            </button>
            <button type="button" class="btn btn-icon-xs btn-del-file" data-delete-file="${esc(f.id)}" aria-label="מחיקת ${esc(f.name)}" title="מחיקת הקובץ מהחדר">
              ${ICON.trash}
            </button>
          </div>
        </li>`;
    }).join("");

    return `${head}<ul class="room-files-items">${rows}</ul>`;
  }

  function renderRoster() {
    $("#rosterDialog").innerHTML = rosterHTML();
    renderSeats();
  }

  function renderRoomFiles() {
    $("#roomFilesDesktop").innerHTML = roomFilesHTML(false);
    $("#roomFilesDialog").innerHTML = `<div class="room-files-wrap">${roomFilesHTML(true)}</div>`;
    if (state.files.length) {
      filesCountMobile.textContent = String(state.files.length);
      filesCountMobile.hidden = false;
    } else {
      filesCountMobile.hidden = true;
    }
  }

  function renderStaged() {
    renderTablePapers();
    if (!state.staged.length && !state.uploadingNames.length) {
      stagedList.hidden = true;
      stagedList.innerHTML = "";
      updateSend();
      return;
    }
    stagedList.hidden = false;
    const uploadingHTML = state.uploadingNames.map((n) => `
      <span class="staged-chip uploading">
        <span>מעבד…</span>
        <span class="name"><bdi dir="ltr">${esc(n)}</bdi></span>
      </span>`).join("");

    const stagedHTML = state.staged.map((f) => {
      const rawUrl = `/api/files/${encodeURIComponent(f.id)}/raw`;
      const lead = f.kind === "image" ? `<img src="${rawUrl}" alt="" />` : ICON.file;
      let sub = `<bdi class="tnum" dir="ltr">${fmtBytes(f.size)}</bdi>`;
      if (f.status === "error") sub = "לא ניתן לקריאה";
      else if (f.is_chunked) sub = `${f.chunk_count} קטעים (מאגר מקומי)`;
      else if (f.ocr_used) sub = "OCR";
      return `
        <span class="staged-chip ${f.status === "error" ? "err" : ""}" title="${esc(f.note || f.name)}">
          ${lead}
          <span class="name"><bdi dir="ltr">${esc(f.name)}</bdi></span>
          <span class="sub">${sub}</span>
          <button type="button" class="rm" data-unstage="${esc(f.id)}" aria-label="הסרת ${esc(f.name)} מההודעה">${ICON.x}</button>
        </span>`;
    }).join("");

    stagedList.innerHTML = uploadingHTML + stagedHTML;
    updateSend();
  }

  /* ------------------------------------------------------------ file upload & management */
  function validateClientFiles(fileList) {
    const valid = [];
    const errors = [];
    const maxBytes = state.maxMb * 1024 * 1024;
    for (const file of fileList) {
      const dot = file.name.lastIndexOf(".");
      const ext = dot >= 0 ? file.name.slice(dot).toLowerCase() : "";
      if (!ALLOWED_EXTS.has(ext)) {
        errors.push(`סוג הקובץ (${ext || "ללא סיומת"}) של „${file.name}” אינו נתמך. נתמכים: PDF, DOCX, PPTX, XLSX, CSV, TXT/MD, PNG, JPG, WEBP.`);
        continue;
      }
      if (file.size <= 0) {
        errors.push(`הקובץ „${file.name}” ריק.`);
        continue;
      }
      if (file.size > maxBytes) {
        errors.push(`הקובץ „${file.name}” גדול מדי (${(file.size / (1024 * 1024)).toFixed(1)} מ״ב) – המגבלה היא ${state.maxMb} מ״ב לקובץ.`);
        continue;
      }
      valid.push(file);
    }
    return { valid, errors };
  }

  async function uploadFiles(fileList, stageForMessage = true) {
    const arr = Array.from(fileList || []);
    if (!arr.length) return;
    showComposerAlert("", "");

    const { valid, errors } = validateClientFiles(arr);
    if (errors.length) {
      showComposerAlert("err", errors.join(" "));
    }
    if (!valid.length) return;

    state.uploadingNames.push(...valid.map((f) => f.name));
    renderStaged();

    const fd = new FormData();
    valid.forEach((f) => fd.append("files", f));

    try {
      const resp = await fetch("/api/files", { method: "POST", body: fd });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok && !data.uploaded) {
        showComposerAlert("err", data.error || (data.errors && data.errors.join(" ")) || "העלאת הקבצים נכשלה.");
        return;
      }
      if (data.files) state.files = data.files;
      const uploaded = data.uploaded || [];
      if (stageForMessage) {
        for (const rec of uploaded) {
          if (!state.staged.some((s) => s.id === rec.id)) state.staged.push(rec);
        }
      }
      if (data.errors && data.errors.length) {
        showComposerAlert("err", data.errors.join(" "));
      } else {
        const chunked = uploaded.filter((u) => u.is_chunked);
        const partialOrErr = uploaded.filter((u) => u.status === "error" || u.status === "partial");
        if (chunked.length) {
          const msg = chunked.map((u) => `„${u.name}” ארוך ולכן פוצל ל-${u.chunk_count} קטעים במאגר הווקטורי המקומי – יישלפו הקטעים הרלוונטיים לכל שאלה.`).join(" ");
          showComposerAlert("info", msg);
        } else if (partialOrErr.length) {
          showComposerAlert("info", partialOrErr.map((u) => `${u.name}: ${u.note}`).join(" "));
        }
      }
      renderRoomFiles();
    } catch {
      showComposerAlert("err", "שגיאת תקשורת בעת העלאת הקבצים לשרת.");
    } finally {
      state.uploadingNames = [];
      fileInput.value = "";
      renderStaged();
      input.focus();
    }
  }

  async function detachFromMessage(msgId, fileId) {
    try {
      const r = await fetch(`/api/messages/${msgId}/attachments/${encodeURIComponent(fileId)}`, { method: "DELETE" });
      if (!r.ok) throw new Error(r.status);
      const data = await r.json();
      const idx = state.messages.findIndex((m) => m.id === Number(msgId));
      if (idx >= 0 && data.message) {
        state.messages[idx] = data.message;
        const art = thread.querySelector(`article.msg[data-id="${msgId}"]`);
        if (art) art.innerHTML = msgInnerHTML(data.message);
      }
      if (data.files) {
        state.files = data.files;
        renderRoomFiles();
      }
      toast("הקובץ הוסר מההודעה.");
    } catch {
      toast("הסרת הקובץ מההודעה נכשלה.");
    }
  }

  function promptDeleteFile(fileId) {
    const f = state.files.find((x) => x.id === fileId);
    if (!f) return;
    state.pendingDeleteId = fileId;
    $("#deleteFileText").innerHTML = `הקובץ <bdi dir="ltr" class="mono">${esc(f.name)}</bdi> יימחק מתיקיית ההעלאות ולא יהיה זמין עוד לסוכנים.`;
    $("#deleteFileDialog").showModal();
  }

  async function confirmDeleteFile() {
    const fileId = state.pendingDeleteId;
    state.pendingDeleteId = null;
    $("#deleteFileDialog").close();
    if (!fileId) return;
    try {
      const r = await fetch(`/api/files/${encodeURIComponent(fileId)}`, { method: "DELETE" });
      if (!r.ok) throw new Error(r.status);
      const data = await r.json();
      state.files = data.files || [];
      state.staged = state.staged.filter((s) => s.id !== fileId);
      if (data.messages) {
        state.messages = data.messages;
        renderAll();
      }
      renderStaged();
      renderRoomFiles();
      toast("הקובץ נמחק מהחדר.");
    } catch {
      toast("מחיקת הקובץ נכשלה.");
    }
  }

  /* ------------------------------------------------------------ data & chat */
  async function loadState() {
    try {
      const r = await fetch("/api/state");
      if (!r.ok) throw new Error(r.status);
      const data = await r.json();
      Object.assign(state, {
        messages: data.messages || [],
        files: data.files || [],
        agents: data.agents || {},
        knowledge: data.knowledge || {},
        maxMb: (data.limits && data.limits.max_mb) || 25,
        usage: data.usage || null,
      });
      renderRoster(); renderRoomFiles(); renderAll(); renderUsage();
      if (knowledgeBusy()) pollKnowledge();
    } catch {
      thread.innerHTML = `<div class="empty"><h2>לא הצלחתי להתחבר לשרת</h2><p>ודאו שהאפליקציה רצה (<bdi dir="ltr" class="mono">start.bat</bdi>) ורעננו את הדף.</p><button class="btn btn-outline" onclick="location.reload()">ניסיון נוסף</button></div>`;
    }
  }
  const knowledgeBusy = () => {
    const k = state.knowledge || {};
    return (k.alon && k.alon.state === "indexing") || (k.lior && k.lior.design_web && k.lior.design_web.state === "building");
  };
  let pollTimer;
  function pollKnowledge() {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      try {
        const wasBuilding = state.knowledge.lior && state.knowledge.lior.design_web && state.knowledge.lior.design_web.state === "building";
        state.knowledge = await (await fetch("/api/knowledge")).json();
        renderRoster();
        const dw = state.knowledge.lior && state.knowledge.lior.design_web;
        if (wasBuilding && dw && dw.state !== "building") {
          toast(dw.state === "error" ? "בניית הידע העיצובי של ליאור נכשלה. פרטים ברשימת הצוות." : "ליאור סיימה לבנות את design-web.md.");
          fetch("/api/usage").then((r) => r.json()).then((u) => { state.usage = u; renderUsage(); }).catch(() => {});
        }
        if (knowledgeBusy()) pollKnowledge();
      } catch { pollKnowledge(); }
    }, 2500);
  }

  async function send() {
    const text = input.value.trim();
    const stagedSnapshot = [...state.staged];
    const fileIds = stagedSnapshot.map((f) => f.id);
    if ((!text && !fileIds.length) || state.busy || state.uploadingNames.length) return;

    const target = state.target || null;
    let delivered = false;
    setBusy(true);
    showComposerAlert("", "");
    input.value = ""; autosize();
    state.staged = []; renderStaged(); renderRoomFiles();
    state._manual = ""; setTarget("", false);

    try {
      const resp = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, target, file_ids: fileIds }),
      });
      if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);
      const reader = resp.body.getReader(); const dec = new TextDecoder();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const chunk = buf.slice(0, idx); buf = buf.slice(idx + 2);
          const line = chunk.split("\n").find((l) => l.startsWith("data:"));
          if (line) {
            const ev = JSON.parse(line.slice(5));
            if (ev.type === "message") delivered = true;
            handleEvent(ev);
          }
        }
      }
    } catch {
      toast("החיבור לשרת נכשל. ההודעות שכבר נשמרו יופיעו אחרי רענון.");
      if (!delivered) {
        if (!input.value) { input.value = text; autosize(); }
        if (!state.staged.length && stagedSnapshot.length) { state.staged = stagedSnapshot; renderStaged(); renderRoomFiles(); }
      }
    } finally {
      clearAllTyping(); setBusy(false); input.focus();
    }
  }
  function handleEvent(ev) {
    switch (ev.type) {
      case "message": state.messages.push(ev.message); appendMessage(ev.message); break;
      case "files_updated": state.files = ev.files || []; renderRoomFiles(); break;
      case "typing": setTyping(ev.agent, ev.phase); break;
      case "typing_end": clearTyping(ev.agent); break;
      case "error": toast(ev.message); break;
      case "usage": state.usage = ev.usage; renderUsage(); break;
    }
  }

  /* ------------------------------------------------------------ cost meter */
  function fmtUsd(v) {
    const n = Number(v) || 0;
    return "$" + (n > 0 && n < 0.01 ? n.toFixed(4) : n.toFixed(2));
  }
  const fmtNum = (n) => (Number(n) || 0).toLocaleString("he-IL");
  function renderUsage() {
    const u = state.usage;
    if (!u) return;
    $("#costValue").textContent = fmtUsd(u.today.cost_usd);
    const row = (label, b) => `
      <tr><th scope="row">${label}</th>
        <td><bdi dir="ltr" class="tnum">${fmtUsd(b.cost_usd)}</bdi></td>
        <td><bdi class="tnum">${fmtNum(b.calls)}</bdi></td>
        <td><bdi class="tnum">${fmtNum(b.input_tokens)}</bdi></td>
        <td><bdi class="tnum">${fmtNum(b.output_tokens)}</bdi></td>
        <td><bdi class="tnum">${fmtNum(b.web_searches)}</bdi></td></tr>`;
    const models = Object.entries(u.total.by_model || {}).map(([m, b]) =>
      `<li><bdi dir="ltr" class="mono">${esc(m)}</bdi> · <bdi dir="ltr" class="tnum">${fmtUsd(b.cost_usd)}</bdi></li>`).join("");
    $("#usageBody").innerHTML = `
      <div class="usage-table-wrap"><table class="usage-table">
        <thead><tr><th></th><th>עלות</th><th>קריאות</th><th>טוקנים נכנסים</th><th>טוקנים יוצאים</th><th>חיפושים</th></tr></thead>
        <tbody>${row("הסבב האחרון", u.last_round)}${row("מאז הפעלת האפליקציה", u.session)}${row("היום", u.today)}${row("סה״כ", u.total)}</tbody>
      </table></div>
      ${models ? `<p class="roster-title">לפי מודל (סה״כ)</p><ul class="usage-models">${models}</ul>` : ""}
      <p class="dialog-text">הערכה בלבד, לפי המחירון ב-<bdi dir="ltr" class="mono">config.yaml</bdi> (<bdi dir="ltr" class="mono">pricing</bdi>). החיוב המדויק מופיע ב-Claude Console.</p>`;
  }

  /* ------------------------------------------------------------ composer & events */
  function setBusy(b) { state.busy = b; sendBtn.classList.toggle("busy", b); updateSend(); }
  function updateSend() {
    sendBtn.disabled = state.busy || state.uploadingNames.length > 0 || (!input.value.trim() && state.staged.length === 0);
  }
  function autosize() {
    input.style.height = "auto";
    const next = Math.min(input.scrollHeight, 200);
    input.style.height = next + "px";
    input.style.overflowY = input.scrollHeight > 200 ? "auto" : "hidden";
  }

  function setTarget(t, focus = true) {
    state.target = t;
    group.querySelectorAll(".toggle").forEach((b) => {
      const on = b.dataset.target === t;
      b.setAttribute("aria-checked", on); b.tabIndex = on ? 0 : -1;
      if (on && focus) b.focus();
    });
    renderSeats();
  }

  /* seats at the table pick who the next message goes to; the table itself is the file drop zone */
  $("#stage").addEventListener("click", (e) => {
    const seat = e.target.closest("[data-seat]"); if (!seat) return;
    const key = seat.dataset.seat;
    const next = state.target === key ? "" : key;
    state._manual = next;
    input.value = input.value.replace(MENTION, "").replace(/^\s+/, "");
    setTarget(next, false); input.focus(); updateSend();
  });
  $("#tableDrop").addEventListener("click", () => { fileInput.dataset.stage = "1"; fileInput.click(); });
  const MENTION = /^\s*@(dana|alon|noa|lior|דנה|אלון|נועה|ליאור)(?![\p{L}\p{N}])/iu;
  const MAP = { dana: "dana", "דנה": "dana", alon: "alon", "אלון": "alon", noa: "noa", "נועה": "noa", lior: "lior", "ליאור": "lior" };
  function syncTargetFromText() {
    const m = input.value.match(MENTION);
    setTarget(m ? MAP[m[1].toLowerCase()] : (state._manual || ""), false);
  }

  group.addEventListener("click", (e) => {
    const b = e.target.closest(".toggle"); if (!b) return;
    state._manual = b.dataset.target;
    input.value = input.value.replace(MENTION, "").replace(/^\s+/, "");
    setTarget(b.dataset.target, false); input.focus(); updateSend();
  });
  group.addEventListener("keydown", (e) => {
    const keys = ["ArrowLeft", "ArrowRight", "Home", "End"]; if (!keys.includes(e.key)) return;
    e.preventDefault();
    const btns = [...group.querySelectorAll(".toggle")];
    let i = btns.findIndex((b) => b.getAttribute("aria-checked") === "true");
    const rtl = document.dir === "rtl";
    if (e.key === "Home") i = 0; else if (e.key === "End") i = btns.length - 1;
    else i = (i + ((e.key === "ArrowLeft") !== rtl ? -1 : 1) + btns.length) % btns.length;
    state._manual = btns[i].dataset.target; setTarget(btns[i].dataset.target);
  });

  attachBtn.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => {
    const stageForMsg = fileInput.dataset.stage !== "0";
    delete fileInput.dataset.stage;
    uploadFiles(fileInput.files, stageForMsg);
  });

  stagedList.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-unstage]");
    if (!btn) return;
    const id = btn.dataset.unstage;
    state.staged = state.staged.filter((f) => f.id !== id);
    renderStaged(); renderRoomFiles();
  });

  thread.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-detach-msg]");
    if (!btn) return;
    detachFromMessage(btn.dataset.detachMsg, btn.dataset.detachFile);
  });

  document.addEventListener("click", (e) => {
    const trig = e.target.closest("[data-trigger-upload]");
    if (trig) {
      fileInput.dataset.stage = "1";
      fileInput.click();
      return;
    }
    const reattach = e.target.closest("[data-reattach]");
    if (reattach) {
      const id = reattach.dataset.reattach;
      const existingIdx = state.staged.findIndex((s) => s.id === id);
      if (existingIdx >= 0) {
        state.staged.splice(existingIdx, 1);
      } else {
        const rec = state.files.find((f) => f.id === id);
        if (rec) state.staged.push(rec);
      }
      renderStaged(); renderRoomFiles();
      if ($("#filesDialog").open) $("#filesDialog").close();
      input.focus();
      return;
    }
    const del = e.target.closest("[data-delete-file]");
    if (del) {
      promptDeleteFile(del.dataset.deleteFile);
    }
  });

  /* Drag-and-drop & clipboard paste */
  let dragDepth = 0;
  const hasFiles = (e) => e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files");
  chatDropArea.addEventListener("dragenter", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepth++;
    chatDropArea.classList.add("drag-over");
  });
  chatDropArea.addEventListener("dragover", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  });
  chatDropArea.addEventListener("dragleave", (e) => {
    if (!hasFiles(e)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) chatDropArea.classList.remove("drag-over");
  });
  chatDropArea.addEventListener("drop", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepth = 0;
    chatDropArea.classList.remove("drag-over");
    if (e.dataTransfer.files && e.dataTransfer.files.length) {
      uploadFiles(e.dataTransfer.files, true);
    }
  });

  input.addEventListener("paste", (e) => {
    const items = Array.from((e.clipboardData && e.clipboardData.items) || []);
    const pastedFiles = items.filter((it) => it.kind === "file").map((it) => it.getAsFile()).filter(Boolean);
    if (pastedFiles.length) {
      e.preventDefault();
      uploadFiles(pastedFiles, true);
    }
  });

  input.addEventListener("input", () => { autosize(); updateSend(); syncTargetFromText(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
  form.addEventListener("submit", (e) => { e.preventDefault(); send(); });

  /* ------------------------------------------------------------ header actions & dialogs */
  document.querySelectorAll("dialog").forEach((d) => {
    d.addEventListener("click", (e) => { if (e.target === d || e.target.closest("[data-close]")) d.close(); });
  });
  $("#teamBtn").addEventListener("click", () => $("#teamDialog").showModal());
  $("#filesBtn").addEventListener("click", () => $("#filesDialog").showModal());
  $("#confirmDeleteFile").addEventListener("click", confirmDeleteFile);
  $("#clearBtn").addEventListener("click", () => $("#clearDialog").showModal());
  $("#confirmClear").addEventListener("click", async () => {
    $("#clearDialog").close();
    try {
      const r = await fetch("/api/clear", { method: "POST" });
      const data = await r.json().catch(() => ({}));
      state.messages = [];
      if (data.files) state.files = data.files;
      renderAll(); renderRoomFiles();
      toast("השיחה נמחקה. הקבצים בחדר נשמרו וניתנים לצירוף מחדש.");
    } catch { toast("המחיקה נכשלה"); }
  });
  $("#reloadBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget; btn.disabled = true;
    state.knowledge.alon = { ...(state.knowledge.alon || {}), state: "indexing" }; renderRoster();
    try {
      state.knowledge = await (await fetch("/api/knowledge/reload", { method: "POST" })).json();
      renderRoster();
      const al = state.knowledge.alon;
      toast(al.state === "error"
        ? "האינדוקס נכשל. פרטים ברשימת הצוות."
        : "הידע רוענן (מקומי, ללא עלות).");
      if (knowledgeBusy()) pollKnowledge();
    } catch { toast("הרענון נכשל"); }
    btn.disabled = false;
  });

  /* ------------------------------------------------------------ ask-X shortcut */
  thread.addEventListener("click", (e) => {
    const b = e.target.closest("[data-ask]");
    if (!b) return;
    const key = b.dataset.ask;
    const rest = input.value.replace(/^\s*@\S+\s*/, "");
    input.value = `@${PEOPLE[key].name} ${rest}`;
    syncTargetFromText(); autosize(); updateSend();
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  });

  /* ------------------------------------------------------------ meeting summary */
  let summaryMd = "", summaryMdUrl = "";
  $("#summaryBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    if (!state.messages.some((m) => m.kind === "message" || m.kind === "reaction")) { toast("אין עדיין שיחה לסכם."); return; }
    btn.disabled = true; btn.classList.add("busy");
    $("#summaryBody").innerHTML = `<p class="dialog-text">מסכם את הישיבה…</p>`;
    $("#summaryDialog").showModal();
    try {
      const r = await fetch("/api/summary", { method: "POST" });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || "הסיכום נכשל");
      summaryMd = data.markdown;
      $("#summaryBody").innerHTML = markdown(summaryMd.replace(/^\s*#\s+סיכום ישיבה\s*\n/, "")); // the dialog already has this title
      if (summaryMdUrl) URL.revokeObjectURL(summaryMdUrl);
      summaryMdUrl = URL.createObjectURL(new Blob(["﻿" + summaryMd], { type: "text/markdown;charset=utf-8" }));
      const stamp = new Date().toISOString().slice(0, 10);
      Object.assign($("#summaryMd"), { href: summaryMdUrl, download: `meeting-summary-${stamp}.md` });
      $("#summaryDocx").download = `meeting-summary-${stamp}.docx`;
      if (data.usage) { state.usage = data.usage; renderUsage(); }
    } catch (err) {
      summaryMd = "";
      $("#summaryBody").innerHTML = `<p class="dialog-text">${esc(err.message || "הסיכום נכשל")}</p>`;
    } finally { btn.disabled = false; btn.classList.remove("busy"); }
  });
  $("#summaryCopy").addEventListener("click", async () => {
    if (!summaryMd) return;
    try { await navigator.clipboard.writeText(summaryMd); toast("הסיכום הועתק."); } catch { toast("ההעתקה נכשלה"); }
  });
  $("#summaryDocx").addEventListener("click", async (e) => {
    e.preventDefault();
    if (!summaryMd) return;
    const fileName = e.currentTarget.download || "meeting-summary.docx";
    try {
      const r = await fetch("/api/summary/docx", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ markdown: summaryMd }) });
      if (!r.ok) throw new Error();
      const url = URL.createObjectURL(await r.blob());
      const a = document.createElement("a");
      a.href = url; a.download = fileName;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
    } catch { toast("יצירת קובץ Word נכשלה"); }
  });

  $("#costBtn").addEventListener("click", async () => {
    try { state.usage = await (await fetch("/api/usage")).json(); renderUsage(); } catch { /* show last known */ }
    $("#usageDialog").showModal();
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest("[data-design-research]")) return;
    const dw = (state.knowledge.lior && state.knowledge.lior.design_web) || {};
    const max = dw.max_searches || 24;
    const last = dw.last_cost_usd != null ? ` הבנייה הקודמת עלתה בערך ${fmtUsd(dw.last_cost_usd)}.` : "";
    $("#researchText").textContent =
      `ליאור תחקור מחדש ברשת את נושאי העיצוב ותכתוב מחדש את design-web.md (עד ${max} חיפושים, כמה דקות, ברקע). ` +
      `הפעולה עולה קרדיט API.${last} אם הבנייה תיכשל, הקובץ הקודם יישאר.`;
    $("#researchDialog").showModal();
  });
  $("#confirmResearch").addEventListener("click", async () => {
    $("#researchDialog").close();
    try {
      const r = await fetch("/api/knowledge/design-research", { method: "POST" });
      const data = await r.json();
      if (!r.ok) { toast(data.error || "לא ניתן להתחיל את המחקר"); return; }
      state.knowledge = data.knowledge; renderRoster();
      toast(data.started ? "ליאור התחילה לעדכן את מחקר העיצוב ברקע (כמה דקות)." : "המחקר כבר רץ.");
      if (knowledgeBusy()) pollKnowledge();
    } catch { toast("לא ניתן להתחיל את המחקר"); }
  });

  loadState();
  input.focus();
})();
