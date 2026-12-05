(function () {
  const money = (value) => "$" + Math.round(Number(value)).toLocaleString("en-US");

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
})();
