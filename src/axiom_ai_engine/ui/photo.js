"use strict";
// Place a photo, in the panel beside OSAP (photo.py). The photo is redrawn here first, so its position, camera and file
// name never leave this page. The answer is a suggestion to copy into OSAP's own photo tool, which measures it.
(() => {
  const MAX_SIDE = 1568, MAX_CHARS = 1500000; // one request holds 2 MB
  let photo = null, asking = false, lastRun = 0;
  const status = (text) => { $("p-status").textContent = text; $("p-status").hidden = !text; };
  const view = () => document.querySelector('input[name="p-view"]:checked').value;
  function buttons() { $("p-sam").disabled = $("p-claude").disabled = asking; $("p-stop").hidden = !asking; }

  async function load(file) {
    if (!file || asking) return;
    $("p-out").replaceChildren(); status("");
    try {
      if (file.size > 60e6) throw new Error("That photo is too big.");
      const bytes = await file.arrayBuffer();
      const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))].map((b) => b.toString(16).padStart(2, "0")).join("");
      const bitmap = await createImageBitmap(new Blob([bytes], { type: file.type }), { imageOrientation: "from-image" }).catch(() => { throw new Error("That file isn't a photo this page can open. Save it as JPEG or PNG."); });
      let side = MAX_SIDE, data = "";
      const canvas = document.createElement("canvas");
      do {
        const scale = Math.min(1, side / Math.max(bitmap.width, bitmap.height));
        canvas.width = Math.max(16, Math.round(bitmap.width * scale)); canvas.height = Math.max(16, Math.round(bitmap.height * scale));
        const draw = canvas.getContext("2d"); draw.fillStyle = "#fff"; draw.fillRect(0, 0, canvas.width, canvas.height); draw.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        data = canvas.toDataURL("image/jpeg", 0.88); side = Math.round(side * 0.8);
      } while (data.length > MAX_CHARS);
      bitmap.close();
      photo = { data: data.slice(data.indexOf(",") + 1), hash };
      $("p-img").src = data; $("p-work").hidden = false; $("p-drop").classList.add("small");
      $("p-drop").firstChild.textContent = "Choose another photo";
    } catch (error) { photo = null; $("p-work").hidden = false; $("p-img").removeAttribute("src"); status(error.message); }
  }

  function wide(m) { return m >= 20000 ? `somewhere within about ${Math.round(m / 1000).toLocaleString("en-US")} km` : m >= 1000 ? `within about ${Math.round(m / 1000)} km` : `within about ${m} m`; }
  function show(result) {
    const out = [el("p", { class: "o-quiet", text: `From ${result.by.replace(/, through Sam$/, "")}. Suggestions, not answers: check each one.` })];
    if (result.clues.length) out.push(el("strong", { text: "What it saw" }), el("ul", {}, ...result.clues.map((clue) => el("li", { text: clue }))));
    out.push(el("strong", { text: result.places.length ? "Where it might be" : "No place to suggest" }));
    if (!result.places.length) out.push(el("p", { text: "Nothing in the photo points to a place. A caption or a country in the box above can help." }));
    else {
      out.push(el("ol", {}, ...result.places.map((place) => el("li", {}, el("strong", { text: place.name }), el("p", { text: `${place.lat}, ${place.lon}, ${wide(place.within_m)}. ${{ low: "A guess", medium: "Possible", high: "Sure" }[place.sure]}.` }), el("p", { text: place.why })))));
      const copy = el("button", { type: "button", text: "Copy for OSAP", onclick: async () => {
        try { await navigator.clipboard.writeText(JSON.stringify(result)); copy.textContent = "Copied"; } catch { status("Copying didn't work. Try again."); }
      } });
      out.push(copy, el("p", { class: "o-quiet", text: "Paste it in Find the place in a photo, with the same photo file." }));
    }
    $("p-out").replaceChildren(...out);
  }

  async function ask(by) {
    if (!photo || asking) return;
    asking = true; buttons(); $("p-out").replaceChildren();
    const began = Date.now();
    try {
      const { id } = await AxiomOsap.call("POST", "/api/photo", { by, view: view(), hint: $("p-hint").value.trim(), photo: photo.data, sha256: photo.hash });
      lastRun = id;
      for (;;) {
        status(`${by === "claude" ? "Claude" : document.title} is looking at the photo, ${Math.round((Date.now() - began) / 1000)} s`);
        await new Promise((resolve) => setTimeout(resolve, 1000));
        const now = await AxiomOsap.call("GET", "/api/photo");
        if (now.id !== lastRun) throw new Error("Another photo was started.");
        if (now.busy) continue;
        if (now.error) throw new Error(now.error);
        status(""); if (now.result) show(now.result);
        break;
      }
    } catch (error) { status(error instanceof TypeError ? "Sam closed. Open her again, then try once more." : error.message); }
    asking = false; buttons();
  }

  function open(on) { $("o-photo").hidden = !on; AxiomOsap.show(!on); (on ? $("p-file") : $("o-input")).focus(); }
  function forget() { photo = null; $("p-out").replaceChildren(); $("p-work").hidden = true; $("p-img").removeAttribute("src"); $("p-hint").value = ""; $("p-drop").classList.remove("small"); $("p-drop").firstChild.textContent = "Drop a photo here, or press to choose one"; }

  $("o-place").addEventListener("click", () => { if (!AxiomOsap.busy()) open(true); });
  $("p-close").addEventListener("click", () => { AxiomOsap.call("POST", "/api/photo/stop", {}).catch(() => {}); forget(); open(false); });
  $("p-file").addEventListener("change", (event) => { load(event.target.files[0]); event.target.value = ""; });
  for (const kind of ["dragover", "dragleave", "drop"]) $("o-photo").addEventListener(kind, (event) => { event.preventDefault(); $("p-drop").classList.toggle("over", kind === "dragover"); if (kind === "drop") load(event.dataTransfer.files[0]); });
  $("p-sam").addEventListener("click", () => ask("sam"));
  $("p-claude").addEventListener("click", () => ask("claude"));
  $("p-stop").addEventListener("click", () => { status("Stopping…"); AxiomOsap.call("POST", "/api/photo/stop", {}).catch(() => {}); });
  window.addEventListener("sam-locked", () => { forget(); $("o-photo").hidden = true; });
  const check = () => AxiomOsap.call("GET", "/api/photo").then((now) => { $("o-place").hidden = !now.on; }).catch(() => {});
  window.addEventListener("focus", check);
  buttons(); check();
})();
