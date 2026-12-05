(function () {
  const money = (value) => "$" + Math.round(Number(value)).toLocaleString("en-US");
  const clock = (seconds) => Math.floor(seconds / 60) + ":" + String(Math.floor(seconds % 60)).padStart(2, "0");

  // ---------------------------------------------------------------- your uploads, remembered in this browser only
  // The server never lists uploads: a study a visitor adds is reachable only by its link. So the
  // browser keeps the links of its own: [{ id, file, name, state }], newest first.
  // state: reading, then ready (finished, not opened yet) or failed, then opened.
  const uploads = {
    all() {
      try {
        const kept = JSON.parse(localStorage.getItem("reserves.uploads"));
        return Array.isArray(kept) ? kept : [];
      } catch { return []; }
    },
    save(list) {
      try { localStorage.setItem("reserves.uploads", JSON.stringify(list.slice(0, 20))); }
      catch { /* storage is switched off: nothing is remembered, and the pages still work */ }
    },
    set(id, values) {
      const list = this.all(), at = list.findIndex((upload) => upload.id === id);
      if (at < 0) list.unshift({ id, ...values });
      else list[at] = { ...list[at], ...values };
      this.save(list);
    },
    forget(id) { this.save(this.all().filter((upload) => upload.id !== id)); },
  };
  window.reservesUploads = uploads;      // try.js keeps its own upload up to date here

  function whereIs({ slug, page, amount, monthly }) {
    const query = "amount=" + encodeURIComponent(amount) + (monthly ? "&monthly=1" : "");
    return fetch(`/proof/${slug}/${page}.json?${query}`).then((r) => r.json()).catch(() => ({ boxes: [] }));
  }

  function drawHits(sheet, boxes) {
    sheet.querySelectorAll(".hit").forEach((hit) => hit.remove());
    boxes.forEach(([left, top, width, height]) => {
      const hit = document.createElement("div");
      hit.className = "hit";
      hit.style.left = left * 100 + "%";
      hit.style.top = top * 100 + "%";
      hit.style.width = width * 100 + "%";
      hit.style.height = height * 100 + "%";
      sheet.appendChild(hit);
    });
  }

  // ---------------------------------------------------------------- click a number: its PDF page, highlighted
  const panel = document.getElementById("proof");
  const img = document.getElementById("proof-img");
  const sheet = document.getElementById("proof-sheet");
  const scroller = document.getElementById("proof-scroll");
  const title = document.getElementById("proof-title");
  const note = document.getElementById("proof-note");
  const pdfLink = document.getElementById("proof-pdf");
  let request = 0;

  function closeProof() {
    panel.hidden = true;
    document.querySelectorAll("a.num.showing").forEach((a) => a.classList.remove("showing"));
  }

  async function showProof(link) {
    const { slug, page, amount, monthly } = link.dataset;
    const mine = ++request;
    const named = link.closest("[data-name]");
    const name = link.dataset.name || (named && named.dataset.name) || "";
    const shown = money(amount);

    document.querySelectorAll("a.num.showing").forEach((a) => a.classList.remove("showing"));
    link.classList.add("showing");
    drawHits(sheet, []);
    title.textContent = (name ? name + " · " : "") + "page " + page;
    note.textContent = "Finding " + shown + " on the page…";
    pdfLink.href = link.href;
    panel.hidden = false;

    const loaded = new Promise((resolve) => { img.onload = resolve; img.onerror = resolve; });
    img.src = `/proof/${slug}/${page}.png`;
    const [, where] = await Promise.all([loaded, whereIs(link.dataset)]);
    if (mine !== request) return;

    // Wide pages are tables in small print: show them larger.
    const wide = img.naturalWidth > img.naturalHeight;
    sheet.style.width = wide ? "max(210%, min(1400px, 330vw))" : "max(118%, min(860px, 135vw))";
    drawHits(sheet, where.boxes);
    if (where.boxes.length) {
      note.textContent = shown + ", highlighted where it is printed";
      const [left, top, width, height] = where.boxes[0];
      scroller.scrollTo({
        left: (left + width / 2) * sheet.offsetWidth - scroller.clientWidth * 0.72,
        top: (top + height / 2) * sheet.offsetHeight - scroller.clientHeight / 2,
        behavior: "smooth",
      });
    } else {
      note.textContent = monthly
        ? shown + " is a yearly figure worked out from this page"
        : shown + " is on this page (this PDF does not give its exact position)";
      scroller.scrollTo({ left: 0, top: 0 });
    }
  }

  document.addEventListener("click", (event) => {
    const link = event.target.closest("a.num[data-page]");
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.button !== 0) return;
    event.preventDefault();
    showProof(link);
  });
  document.getElementById("proof-close").addEventListener("click", closeProof);
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") closeProof(); });

  // ---------------------------------------------------------------- percent funded bars
  // Set from script, not a style attribute, so the page's security policy can forbid inline styles.
  document.querySelectorAll(".fill[data-width]").forEach((bar) => { bar.style.width = bar.dataset.width + "%"; });

  // ---------------------------------------------------------------- one community: Summary and Components tabs
  const tabs = [...document.querySelectorAll(".tabs a[data-tab]")];
  if (tabs.length) {
    const names = tabs.map((tab) => tab.dataset.tab);
    function showTab() {
      const wanted = location.hash.slice(1);
      const name = names.includes(wanted) ? wanted : names[0];
      tabs.forEach((tab) => tab.classList.toggle("on", tab.dataset.tab === name));
      names.forEach((each) => { document.getElementById("tab-" + each).hidden = each !== name; });
    }
    window.addEventListener("hashchange", () => { showTab(); window.scrollTo({ top: 0 }); });
    showTab();
  }

  // ---------------------------------------------------------------- choosing a building part searches straight away
  document.querySelectorAll("select[data-submit]").forEach((select) => {
    select.addEventListener("change", () => select.form.submit());
  });

  // ---------------------------------------------------------------- upload: choose or drop a PDF, it starts by itself
  const drop = document.getElementById("drop");
  if (drop) {
    const file = document.getElementById("file");
    const dropTitle = document.getElementById("drop-title");
    const dropHint = document.getElementById("drop-hint");

    function send() {
      if (!file.files.length) return;
      if (file.files[0].size > 25 * 1024 * 1024) {   // the server refuses it too; this saves sending it
        location.href = "/studies?error=too-big";
        return;
      }
      dropTitle.textContent = "Sending " + file.files[0].name + "…";
      dropHint.textContent = "The next page shows it being read.";
      drop.submit();
    }
    file.addEventListener("change", send);
    ["dragenter", "dragover"].forEach((type) => drop.addEventListener(type, (event) => { event.preventDefault(); drop.classList.add("over"); }));
    ["dragleave", "drop"].forEach((type) => drop.addEventListener(type, (event) => { event.preventDefault(); drop.classList.remove("over"); }));
    drop.addEventListener("drop", (event) => {
      if (!event.dataTransfer.files.length) return;
      file.files = event.dataTransfer.files;
      send();
    });
  }
  document.querySelectorAll("form.sample").forEach((form) => form.addEventListener("submit", () => {
    const button = form.querySelector("button");
    button.textContent = "Starting…";
    setTimeout(() => { button.disabled = true; }, 0);
  }));

  // ---------------------------------------------------------------- your uploads: a chip on every page, a list on Reserve studies
  const chip = document.getElementById("jobchip");
  const chipText = document.getElementById("jobchip-text");
  const mine = document.getElementById("mine");
  const mineRows = document.getElementById("mine-rows");
  const watched = (document.getElementById("job") || { dataset: {} }).dataset.job;   // its own page shows it in full
  const jobs = new Map();                // id -> the server's last answer, with when it came
  let ticking = null;

  const opened = location.pathname.match(/^\/study\/(u-[0-9a-f]+)$/);
  if (opened && uploads.all().some((upload) => upload.id === opened[1])) uploads.set(opened[1], { state: "opened" });

  function element(tag, className, ...children) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    node.append(...children);
    return node;
  }

  function link(text, href, className, newTab) {
    const a = element("a", className, text);
    a.href = href;
    if (newTab) { a.target = "_blank"; a.rel = "noopener"; }
    return a;
  }

  function secondsOf(job) {
    return job.seconds + (job.step === "done" || job.step === "failed" ? 0 : (Date.now() - job.at) / 1000);
  }

  function uploadRow(upload, job) {
    if (job.step !== "done") {
      const reading = element("span", "running", element("i", "spinner"), "Reading · " + clock(secondsOf(job)));
      return element("tr", "",
        element("td", "name", link(job.filename, `/try/${upload.id}`, "quiet")), element("td", "", "–"),
        element("td", "r", "–"), element("td", "r", String(job.pages)),
        element("td", "r", job.components ? job.components + " so far" : "–"), element("td", "r", reading),
        element("td", "r", link("Watch →", `/try/${upload.id}`, "more")));
    }
    const read = job.read || {}, n = job.numbers;
    return element("tr", "",
      element("td", "name", link(read.community || upload.name || job.filename, `/study/${upload.id}`, "quiet")),
      element("td", "", read.firm || "–"), element("td", "r", read.year ? String(read.year) : "–"),
      element("td", "r", String(job.pages)), element("td", "r", String(job.components)),
      element("td", "r", n ? (n.found + n.moved) + " of " + (n.found + n.moved + n.not_found) : "–"),
      element("td", "r", link("PDF ↗", `/source/${upload.id}.pdf`, "more", true)));
  }

  function drawUploads() {
    const list = uploads.all();
    const first = list.find((upload) => upload.id !== watched && ["reading", "ready", "failed"].includes(upload.state));
    chip.hidden = !first;
    if (first) {
      const job = jobs.get(first.id);
      chip.className = "jobchip" + (first.state === "ready" ? " ready" : first.state === "failed" ? " stopped" : "");
      chip.href = first.state === "ready" ? `/study/${first.id}` : `/try/${first.id}`;
      chipText.textContent = first.state === "ready" ? (first.name || first.file) + " is ready · Open →"
        : first.state === "failed" ? first.file + " could not be read · See why →"
        : "Reading " + first.file + (job ? " · " + clock(secondsOf(job)) : "");
    }
    if (mineRows) {
      const rows = list.filter((upload) => upload.state !== "failed" && jobs.has(upload.id))
        .map((upload) => uploadRow(upload, jobs.get(upload.id)));
      mineRows.replaceChildren(...rows);
      mine.hidden = !rows.length;
    }
  }

  async function ask(upload) {
    let response;
    // after: this page lists no components, so none are sent
    try { response = await fetch(`/try/${upload.id}/status?after=100000`); }
    catch { return; }
    if (response.status === 404) { uploads.forget(upload.id); jobs.delete(upload.id); return; }
    if (!response.ok) return;
    const job = { ...await response.json(), at: Date.now() };
    jobs.set(upload.id, job);
    if (job.step === "failed") uploads.set(upload.id, { state: "failed" });
    else if (job.step === "done" && upload.state === "reading") {
      uploads.set(upload.id, { state: "ready", name: (job.read && job.read.community) || job.filename });
    }
  }

  async function refreshUploads() {
    // Uploads still being read are asked about every time; finished ones once, and only where they are listed.
    const wanted = uploads.all().filter((upload) => upload.id !== watched
      && (upload.state === "reading" || (mineRows && !jobs.has(upload.id))));
    await Promise.all(wanted.map(ask));
    drawUploads();
    const reading = uploads.all().some((upload) => upload.state === "reading" && upload.id !== watched);
    if (reading && !ticking) ticking = setInterval(drawUploads, 1000);
    if (!reading && ticking) { clearInterval(ticking); ticking = null; }
    if (reading) setTimeout(refreshUploads, 3000);
  }
  if (uploads.all().length) refreshUploads();
})();
