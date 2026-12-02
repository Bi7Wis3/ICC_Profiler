// Job page, custom target colors: add and remove colors without reloading
// the page, so a PDF opened in the color picker stays open and several
// colors can be picked from it one after another.
(function () {
  const list = document.getElementById("target-colors-list");
  const addForm = document.getElementById("target-color-add-form");
  const message = document.getElementById("target-colors-message");
  if (!list || !addForm || !message || !window.fetch || !window.DOMParser) return;

  function show(ok, text) {
    message.textContent = text;
    message.className = "flash " + (ok ? "flash-ok" : "flash-error");
    message.hidden = false;
  }

  // The server answers with a redirect to the job page; its ?ok= / ?error=
  // carries the message and the page itself carries the updated list.
  async function send(form) {
    const buttons = form.querySelectorAll("button");
    buttons.forEach((b) => (b.disabled = true));
    try {
      const resp = await fetch(form.action, { method: "POST", body: new FormData(form) });
      const params = new URL(resp.url).searchParams;
      const fresh = new DOMParser()
        .parseFromString(await resp.text(), "text/html")
        .getElementById("target-colors-list");
      if (fresh) list.innerHTML = fresh.innerHTML;
      const ok = !params.has("error");
      show(ok, params.get(ok ? "ok" : "error") || (resp.ok ? "Done." : "Something went wrong."));
      return ok;
    } catch (e) {
      show(false, "Could not reach the profiler: " + e.message);
      return false;
    } finally {
      buttons.forEach((b) => (b.disabled = false));
    }
  }

  addForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (await send(addForm)) {
      // Keep the picked device values; clear what belongs to this one color.
      addForm.querySelectorAll('input[name="name"], input[name="target_lab"]').forEach((i) => (i.value = ""));
      addForm.querySelector('input[name="name"]').focus();
    }
  });

  list.addEventListener("submit", (e) => {
    if (!e.target.classList.contains("target-color-remove-form")) return;
    e.preventDefault();
    send(e.target);
  });
})();
