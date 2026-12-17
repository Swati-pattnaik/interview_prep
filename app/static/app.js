// Today page: autosave drafts and multiple-choice picks, CodeMirror for coding questions, progress. Report page: poll until done.
(function () {
  const timers = {};
  function save(qid, text) {
    clearTimeout(timers[qid]);
    timers[qid] = setTimeout(async () => {
      const el = document.getElementById("saved-" + qid);
      try {
        const r = await fetch("/api/draft", {method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({question_id: Number(qid), text})});
        const j = await r.json();
        if (el) el.textContent = r.ok ? "Draft saved at " + j.saved_at : "Draft not saved. The set may already be submitted.";
      } catch (e) { if (el) el.textContent = "Draft not saved: the app isn't reachable. Keep this tab open and it will retry when you type."; }
      progress();
    }, 800);
  }
  const editors = {};
  function progress() {
    const p = document.getElementById("progress");
    if (!p) return;
    const areas = document.querySelectorAll("textarea[data-qid]");
    let n = 0;
    areas.forEach(t => {
      const v = editors[t.dataset.qid] ? editors[t.dataset.qid].getValue() : t.value;
      const done = v.trim() !== "";
      if (done) n++;
      const tick = document.querySelector('.ticks a[data-qid="' + t.dataset.qid + '"]');
      if (tick) tick.classList.toggle("done", done);
    });
    const picks = document.querySelectorAll(".ticks a[data-mcq]");
    picks.forEach(a => {
      const done = !!document.querySelector('input[data-mcq="' + a.dataset.mcq + '"]:checked');
      if (done) n++;
      a.classList.toggle("done", done);
    });
    p.textContent = n + " of " + (areas.length + picks.length) + " answered";
  }
  document.querySelectorAll("textarea[data-qid]").forEach(t => {
    const qid = t.dataset.qid;
    if (t.dataset.code === "1" && window.CodeMirror) {
      const cm = CodeMirror.fromTextArea(t, {mode: "python", lineNumbers: true, indentUnit: 4, tabSize: 4,
        extraKeys: {Tab: cm => cm.replaceSelection("    ")}});
      editors[qid] = cm;
      cm.on("change", () => { cm.save(); save(qid, cm.getValue()); });
    } else {
      t.addEventListener("input", () => save(qid, t.value));
    }
  });
  // Multiple choice: save each pick as it's made
  document.querySelectorAll("input[data-mcq]").forEach(r => r.addEventListener("change", async () => {
    progress();
    try {
      await fetch("/api/mcq", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({mcq_id: Number(r.dataset.mcq), choice: Number(r.value)})});
    } catch (e) { /* the pick is still in the form and is sent on submit */ }
  }));
  const form = document.getElementById("answers");
  if (form) form.addEventListener("submit", () => Object.values(editors).forEach(cm => cm.save()));
  progress();

  // Waiting for generation
  if (document.getElementById("empty") && location.search.includes("generating")) {
    const s = document.getElementById("gen-status");
    s.textContent = "Claude is writing your questions. This can take a few minutes.";
    setInterval(async () => {
      const j = await (await fetch("/api/status")).json();
      if (j.status) location.href = "/";
      else if (j.error) s.textContent = "Writing the questions failed: " + j.error;
    }, 5000);
  }
  // Waiting for Claude to read the resume
  const reading = document.getElementById("reading");
  if (reading) {
    setInterval(async () => {
      const j = await (await fetch("/api/profile/status")).json();
      if (j.status !== "reading") location.reload();
    }, 4000);
  }
  // Waiting for grading
  const pending = document.getElementById("pending");
  if (pending) {
    setInterval(async () => {
      const j = await (await fetch("/api/day/" + pending.dataset.iso + "/status")).json();
      if (j.status !== pending.dataset.status || (j.error && !pending.dataset.err)) location.reload();
    }, 8000);
  }
})();
