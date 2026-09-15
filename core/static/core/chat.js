(function () {
  function csrf() {
    const m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }

  async function ask(question) {
    const r = await fetch("/chat/api/", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrf(),
      },
      body: JSON.stringify({ question: question }),
    });
    let data = {};
    try { data = await r.json(); } catch (_) { data = {}; }
    if (!r.ok || data.ok === false) {
      const err = new Error(data.error || "Could not answer.");
      err.status = r.status;
      throw err;
    }
    return data;
  }

  window.StockflowChat = { ask: ask, csrf: csrf };
})();
