// The progress page of an upload: asks the server how far the job is, every 1.5 seconds.
(function () {
  const steps = [...document.querySelectorAll("#steps li")];
  const jobId = document.getElementById("steps").dataset.job;
  const order = ["waiting", "reading", "checking", "loading", "done"];

  async function poll() {
    let job;
    try { job = await (await fetch(`/try/${jobId}/status`)).json(); }
    catch { return setTimeout(poll, 3000); }

    const seconds = job.seconds || 0;
    document.getElementById("clock").textContent =
      Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");

    const at = order.indexOf(job.step);
    steps.forEach((li) => {
      const mine = order.indexOf(li.dataset.step);
      li.className = job.step === "failed" ? "" : mine < at ? "done" : mine === at ? "now" : "";
    });
    if (job.components) {
      document.getElementById("reading-note").textContent = job.components + " components so far";
    }
    if (job.numbers) {
      const n = job.numbers, total = n.found + n.moved + n.not_found;
      document.getElementById("checking-note").textContent =
        (n.found + n.moved) + " of " + total + " numbers found on their PDF page.";
    }

    if (job.step === "done") { location.href = `/study/${jobId}`; return; }
    if (job.step === "failed") {
      const failed = document.getElementById("failed");
      failed.textContent = job.error;
      failed.hidden = false;
      document.getElementById("keep").hidden = true;
      return;
    }
    setTimeout(poll, 1500);
  }
  poll();
})();
