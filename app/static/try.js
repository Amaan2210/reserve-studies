// The page of an upload while it is read. It asks the server how far the job is every 1.5 seconds
// and shows the time against what is usual, the step it is on, and what the AI has written so far.
(function () {
  const $ = (id) => document.getElementById(id);
  const page = $("job");
  const jobId = page.dataset.job, file = page.dataset.file, pages = page.dataset.pages;
  const uploads = window.reservesUploads;
  const order = ["reading", "checking", "loading", "done"];
  const money = (value) => "$" + Math.round(Number(value)).toLocaleString("en-US");
  const clock = (seconds) => Math.floor(seconds / 60) + ":" + String(Math.floor(seconds % 60)).padStart(2, "0");
  const tail = $("tail");

  let job = null;          // the server's last answer
  let heardAt = 0;         // when it came, so the clock runs on between answers
  let lost = false;        // the last question got no answer
  let read = {};           // the study's own facts, once the AI has written them
  let shown = 0;           // components in the table
  let lastPage = null;     // PDF page of the newest one
  let follow = true;       // the table stays on its newest row until the visitor scrolls up
  let added = false;       // rows came in since the table was last drawn

  uploads.set(jobId, { file, state: "reading" });
  tail.addEventListener("scroll", () => { follow = tail.scrollHeight - tail.scrollTop - tail.clientHeight < 30; });

  function cell(text, className) {
    const td = document.createElement("td");
    if (className) td.className = className;
    td.textContent = text;
    return td;
  }

  function add(components) {
    if (!components.length) return;
    const fresh = shown > 0 && components.length <= 5;   // a page opened half-way does not flash every row
    components.forEach((component) => {
      const row = document.createElement("tr");
      if (fresh) row.className = "new";
      const section = cell("");
      if (component.section) {
        const part = document.createElement("span");
        part.className = "part";
        part.textContent = component.section;
        section.appendChild(part);
      }
      row.append(cell(component.name, "name"), section, cell(money(component.cost), "r"), cell(component.page, "r"));
      $("rows").appendChild(row);
    });
    shown += components.length;
    lastPage = components[components.length - 1].page;
    added = true;
  }

  function fact(id, text) {
    $(id).hidden = text === null;
    $(id).querySelector("b").textContent = text || "";
    return text !== null;
  }

  function stageNote(step, at) {
    const mine = order.indexOf(step);
    if (job.step === "failed") return "";
    if (step === "reading") {
      if (mine < at) return job.components + " components";
      if (job.step === "waiting") return "In line. Two studies are read at a time.";
      return shown ? shown + " components so far · now on page " + lastPage : "Going through all " + pages + " pages";
    }
    if (step === "checking") {
      if (mine === at) return "Looking for each number on its PDF page";
      const n = job.numbers;
      return mine < at && n ? (n.found + n.moved) + " of " + (n.found + n.moved + n.not_found) + " found on their PDF page" : "";
    }
    return job.step === "done" ? "Opening the study…" : mine === at ? "Saving " + job.components + " components" : "";
  }

  function draw() {
    if (!job) return;
    const failed = job.step === "failed", done = job.step === "done";
    const at = order.indexOf(job.step === "waiting" ? "reading" : job.step);
    const seconds = job.seconds + (failed || done ? 0 : (Date.now() - heardAt) / 1000);
    const slow = !failed && !done && job.expected && seconds > job.expected + Math.max(30, job.expected / 2);
    const name = read.community;

    $("title").textContent = name ? (done ? name : "Reading " + name) : "Reading the study";
    $("meta").textContent = [
      file, pages + " pages",
      read.city && read.state ? read.city + ", " + read.state : null,
      read.units ? read.units + " homes" : null,
      read.firm ? (read.year ? read.year + " " : "") + "study by " + read.firm : null,
    ].filter(Boolean).join(" · ");
    document.title = (done ? (name || file) + " is ready" : failed ? "Reading stopped" : clock(seconds) + " · Reading " + file) + " · Reserves";

    $("clock").textContent = clock(seconds);
    $("expect").textContent = failed || done || !job.expected ? ""
      : "of about " + Math.max(1, Math.round(job.expected / 60)) + " min" + (slow ? " · stops by itself at " + clock(job.limit) : "");
    $("live").className = "live" + (failed ? " stopped" : done ? " finished" : slow || lost ? " slow" : "");
    $("live").textContent = failed ? "Stopped" : done ? "Done" : lost ? "Reconnecting…" : slow ? "Slower than usual" : "Working";
    $("track").className = "track" + (failed ? " weak" : slow ? " fair" : "");
    $("fill").style.width = (done ? 100 : job.expected ? Math.min(100, seconds / job.expected * 100) : 0) + "%";

    [...$("stages").children].forEach((li) => {
      const mine = order.indexOf(li.dataset.step);
      li.className = failed ? (mine === 0 ? "failed" : "") : mine < at ? "done" : mine === at ? "now" : "";
      li.querySelector("p").textContent = stageNote(li.dataset.step, at);
    });
    $("fail").hidden = !failed;
    $("fail-text").textContent = job.error || "";
    $("foot").hidden = failed || done;

    const anything = Boolean(name) || shown > 0;
    $("sofar").hidden = failed;
    $("sofar-empty").hidden = anything;
    $("sofar-body").hidden = !anything;
    $("sofar-count").textContent = shown ? shown + " components" : "";
    const n = job.numbers;
    $("sofar-check").className = n ? "okmark" : "meta";
    $("sofar-check").textContent = !anything ? ""
      : n ? (n.found + n.moved) + " of " + (n.found + n.moved + n.not_found) + " numbers found on their PDF page"
      : at === 1 ? "Checking…" : "Not checked yet";
    const facts = [
      fact("fact-percent", read.percent_funded == null ? null : Number(read.percent_funded).toFixed(1) + "%"),
      fact("fact-balance", read.reserve_balance == null ? null : money(read.reserve_balance)),
      fact("fact-paid", read.paid_in_per_year == null ? null : money(read.paid_in_per_year)),
    ];
    $("fact-percent").parentElement.hidden = !facts.some(Boolean);

    // After the table is on screen, or it has no height to scroll.
    if (added && follow && !tail.matches(":hover")) tail.scrollTop = tail.scrollHeight;
    added = false;
  }

  const ticking = setInterval(draw, 500);

  function end() {
    clearInterval(ticking);
    draw();
  }

  async function poll() {
    let response;
    try { response = await fetch(`/try/${jobId}/status?after=${shown}`); }
    catch { response = null; }

    if (response && response.status === 404) {      // the server no longer has this upload
      job = { step: "failed", seconds: job ? job.seconds : 0, error: "This upload is no longer on the server." };
      uploads.forget(jobId);
      return end();
    }
    if (!response || !response.ok) {
      lost = true;
      draw();
      return setTimeout(poll, 3000);
    }
    job = await response.json();
    heardAt = Date.now();
    lost = false;
    if (job.read) {
      read = job.read;
      add(job.read.components);
    }

    if (job.step === "done") {
      uploads.set(jobId, { state: "opened", name: read.community || file });
      end();
      return setTimeout(() => { location.href = `/study/${jobId}`; }, 700);
    }
    if (job.step === "failed") {
      uploads.forget(jobId);       // the visitor is looking at why; there is nothing to come back to
      return end();
    }
    draw();
    setTimeout(poll, 1500);
  }
  poll();

  $("copy").addEventListener("click", async () => {
    const button = $("copy");
    try {
      await navigator.clipboard.writeText(location.href);
      button.textContent = "Link copied";
    } catch {
      button.textContent = "Copy it from the address bar";
    }
    setTimeout(() => { button.textContent = "Copy link"; }, 2000);
  });
})();
