(function(){
  const PRODUCTS = FACTORY_STOCK.products;
  const form = document.getElementById("dashFilters");
  const dateRange = document.getElementById("dateRange");
  const chips = [...document.querySelectorAll("#quickFilters .chip")];
  const productSel = document.getElementById("product");
  const keep = FACTORY_STOCK.keep;

  productSel.innerHTML = '<option value="">All products</option>';
  PRODUCTS.forEach(p => {
    const o = document.createElement("option");
    o.value = p.id;
    o.textContent = (p.name || "") + (p.code ? " (" + p.code + ")" : "");
    if (String(p.id) === String(keep)) o.selected = true;
    productSel.appendChild(o);
  });
  if (window.Lookup) {
    Lookup.attach(productSel, {
      title: "Product",
      placeholder: "All products",
      searchHint: "name / code / category",
      columns: [
        {key: "code", label: "Code", width: "145px"},
        {key: "name", label: "Product"},
        {key: "cat", label: "Category", width: "160px", cls: "muted"},
      ],
      rows: () => [{value:"", code:"", name:"All products", cat:""}].concat(PRODUCTS.map(p => ({
        value: String(p.id), code: p.code || "", name: p.name || "", cat: p.category__name || "",
      }))),
    });
  }

  chips.forEach(c => c.addEventListener("click", () => {
    dateRange.value = c.dataset.range;
    form.submit();
  }));
  dateRange.addEventListener("change", () => form.submit());
  document.getElementById("category").addEventListener("change", () => form.submit());
  productSel.addEventListener("change", () => form.submit());

  const toast = document.getElementById("toast");
  function notify(msg){
    toast.textContent = msg;
    toast.classList.add("show");
    clearTimeout(notify._t);
    notify._t = setTimeout(() => toast.classList.remove("show"), 2200);
  }

  function pill(label, cls){ return '<span class="pill '+cls+'">'+label+"</span>"; }
  const rmRows = JSON.parse(document.getElementById("fs-rm").textContent);
  const fgRows = JSON.parse(document.getElementById("fs-fg").textContent);
  function loc(n, d){ return Number(n).toLocaleString("en-IN", {maximumFractionDigits: d == null ? 3 : d}); }
  function renderRM(rows){
    document.getElementById("rmBody").innerHTML = rows.map(r =>
      '<tr data-bucket="rm"><td>'+r.material+"</td>"+
      '<td class="num">'+(r.opening_disp || loc(r.opening)+" "+r.unit)+"</td>"+
      '<td class="num">'+loc(r.received)+"</td>"+
      '<td class="num">'+loc(r.returned)+"</td>"+
      '<td class="num">'+loc(r.consumed)+"</td>"+
      '<td class="num">'+loc(r.wastage)+"</td>"+
      '<td class="num">'+loc(r.closing)+"</td>"+
      '<td class="num">'+(r.avg_disp || "—")+"</td>"+
      '<td class="num">'+(r.value_disp || "—")+"</td>"+
      "<td>"+pill(r.status, r.statusClass)+"</td></tr>"
    ).join("") || '<tr><td colspan="10">No raw-material movement this period.</td></tr>';
  }
  function renderFG(rows){
    document.getElementById("fgBody").innerHTML = rows.map(r =>
      '<tr data-bucket="fg"><td>'+r.product+"</td>"+
      '<td class="num">'+loc(r.produced, 1)+" "+r.unit+"</td>"+
      '<td class="num">'+loc(r.dispatched, 1)+"</td>"+
      '<td class="num">'+loc(r.returns, 1)+"</td>"+
      '<td class="num">'+loc(r.wastage, 1)+"</td>"+
      '<td class="num">'+loc(r.closing, 1)+"</td>"+
      '<td class="num">'+(r.value_disp || "—")+"</td>"+
      '<td class="num">'+Number(r.dispatchPct).toFixed(1)+"%</td>"+
      "<td>"+pill(r.status, r.statusClass)+"</td></tr>"
    ).join("") || '<tr><td colspan="9">No finished-goods movement this period.</td></tr>';
  }
  renderRM(rmRows); renderFG(fgRows);
  function bindSort(tableId, rows, isRM){
    let state = {key:null, dir:1};
    document.querySelectorAll("#"+tableId+" th.sortable").forEach(th => {
      th.addEventListener("click", () => {
        const key = th.dataset.key;
        state.dir = state.key === key ? -state.dir : 1; state.key = key;
        const sorted = [...rows].sort((a,b) => {
          const av = a[key], bv = b[key];
          if (typeof av === "string") return state.dir * String(av).localeCompare(String(bv));
          return state.dir * ((av||0) - (bv||0));
        });
        if (isRM) renderRM(sorted); else renderFG(sorted);
      });
    });
  }
  bindSort("rmTable", rmRows, true); bindSort("fgTable", fgRows, false);

  const waste = JSON.parse(document.getElementById("fs-waste").textContent);
  document.getElementById("wastageBars").innerHTML = waste.map(w =>
    '<div class="hbar-row"><div>'+w.name+'</div><div class="hbar-track"><div class="hbar-fill'+(w.pct>=30?' warn':'')+'" style="width:'+w.pct+'%"></div></div><div class="hbar-meta num">'+Number(w.qty).toFixed(1)+' MT · '+(w.value_disp||"")+'</div></div>'
  ).join("") || '<div style="color:var(--muted);font-size:13px">No documented wastage (non-reverse adjustments) this period.</div>';

  const variances = JSON.parse(document.getElementById("fs-var").textContent);
  function renderVar(threshold){
    const rows = variances.filter(v => !threshold || Math.abs(Number(v.pct)) > 1);
    document.getElementById("varianceBody").innerHTML = rows.map(v =>
      "<tr><td>"+v.material+"</td>"+
      '<td class="num">'+v.expected_disp+"</td>"+
      '<td class="num">'+v.system_disp+"</td>"+
      '<td class="num">'+v.qty_disp+"</td>"+
      '<td class="num">'+v.value_disp+"</td>"+
      '<td class="num">'+v.pct_disp+"</td>"+
      "<td>"+(v.bad ? pill("Investigate","bad") : pill(v.flag, v.flag==="OK"?"ok":"warn"))+"</td></tr>"
    ).join("") || '<tr><td colspan="7">No variances above threshold.</td></tr>';
  }
  const varThreshold = document.getElementById("varThreshold");
  varThreshold.addEventListener("change", () => renderVar(varThreshold.checked));
  renderVar(true);

  document.querySelectorAll("#valueLegend button").forEach(btn => {
    btn.addEventListener("click", () => {
      const on = btn.getAttribute("aria-pressed") === "true";
      document.querySelectorAll("#valueLegend button").forEach(b => b.setAttribute("aria-pressed","false"));
      if (!on) {
        btn.setAttribute("aria-pressed","true");
        const f = btn.dataset.filter;
        document.querySelectorAll("#rmBody tr, #fgBody tr").forEach(tr => {
          if (f === "rm") tr.classList.toggle("hidden", tr.dataset.bucket !== "rm");
          else if (f === "fg") tr.classList.toggle("hidden", tr.dataset.bucket !== "fg");
          else tr.classList.add("hidden");
        });
        notify("Tables filtered · " + btn.querySelector("span:nth-child(2)").textContent);
      } else {
        document.querySelectorAll("#rmBody tr, #fgBody tr").forEach(tr => tr.classList.remove("hidden"));
        notify("Filter cleared");
      }
    });
  });

  const cs = getComputedStyle(document.documentElement);
  const PALETTE = {
    fg: cs.getPropertyValue("--fg").trim() || "#1d1d1f",
    fg2: cs.getPropertyValue("--fg-2").trim() || "#424245",
    muted: cs.getPropertyValue("--muted").trim() || "#6e6e73",
    meta: cs.getPropertyValue("--meta").trim() || "#86868b",
    danger: cs.getPropertyValue("--danger").trim() || "#dc2626",
    accent: cs.getPropertyValue("--accent").trim() || "#0071e3",
    link: cs.getPropertyValue("--link").trim() || "#0066cc",
    grid: cs.getPropertyValue("--border-soft").trim() || "#e8e8ed"
  };
  const seriesRaw = JSON.parse(document.getElementById("fs-series").textContent);
  const months = seriesRaw.labels || [];
  const series = {
    rm: {labels:["Received","Returned","Consumed"], colors:[PALETTE.fg, PALETTE.danger, PALETTE.muted],
         data:[seriesRaw.rm.received, seriesRaw.rm.returned, seriesRaw.rm.consumed]},
    fg: {labels:["Produced","Dispatched","Returned"], colors:[PALETTE.fg, PALETTE.fg2, PALETTE.danger],
         data:[seriesRaw.fg.produced, seriesRaw.fg.dispatched, seriesRaw.fg.returned]}
  };

  function drawBarLine(canvas, pack){
    const ctx = canvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    const cssW = canvas.parentElement.clientWidth;
    const cssH = canvas.parentElement.clientHeight;
    canvas.width = cssW * dpr; canvas.height = cssH * dpr;
    canvas.style.width = cssW+"px"; canvas.style.height = cssH+"px";
    ctx.setTransform(dpr,0,0,dpr,0,0);
    ctx.clearRect(0,0,cssW,cssH);
    const pad = {t:16,r:16,b:36,l:56};
    const w = cssW-pad.l-pad.r, h = cssH-pad.t-pad.b;
    const flat = pack.data.flat().map(Number);
    const max = Math.max(0.01, ...flat) * 1.15;
    const n = months.length || 1, group = w/n;
    ctx.strokeStyle = PALETTE.grid; ctx.fillStyle = PALETTE.meta; ctx.font = '11px "SF Mono",ui-monospace,monospace';
    ctx.textAlign = "right"; ctx.textBaseline = "middle";
    for (let i=0;i<=4;i++){
      const y = pad.t+h*(i/4);
      ctx.beginPath(); ctx.moveTo(pad.l,y); ctx.lineTo(pad.l+w,y); ctx.stroke();
      ctx.fillText(loc(Math.round(max*(1-i/4)), 0), pad.l-8, y);
    }
    ctx.textAlign = "center"; ctx.textBaseline = "top";
    months.forEach((m,i) => ctx.fillText(m, pad.l+group*i+group/2, pad.t+h+10));
    const barSeries = pack.data.slice(0,2);
    const barW = Math.min(10,(group-12)/(barSeries.length*1.4));
    barSeries.forEach((serie,sIdx) => {
      ctx.fillStyle = pack.colors[sIdx];
      serie.forEach((v,i) => {
        const bh = (Number(v)/max)*h;
        const x = pad.l+group*i+group/2-(barSeries.length*barW*1.2)/2+sIdx*(barW*1.2);
        ctx.fillRect(x, pad.t+h-bh, barW, bh);
      });
    });
    const line = pack.data[2] || [];
    ctx.strokeStyle = pack.colors[2]; ctx.fillStyle = pack.colors[2]; ctx.lineWidth = 2;
    ctx.beginPath();
    line.forEach((v,i) => {
      const x = pad.l+group*i+group/2, y = pad.t+h-(Number(v)/max)*h;
      if (i===0) ctx.moveTo(x,y); else ctx.lineTo(x,y);
    });
    ctx.stroke();
    line.forEach((v,i) => {
      const x = pad.l+group*i+group/2, y = pad.t+h-(Number(v)/max)*h;
      ctx.beginPath(); ctx.arc(x,y,3,0,Math.PI*2); ctx.fill();
    });
    canvas._hits = months.map((m,i) => ({
      x: pad.l+group*i, w: group, month: m,
      values: pack.labels.map((lab,j) => ({label:lab, qty:Number(pack.data[j][i]||0), color:pack.colors[j]}))
    }));
  }

  const movementCanvas = document.getElementById("movementChart");
  let mode = "rm";
  function renderLegend(pack){
    document.getElementById("chartLegend").innerHTML = pack.labels.map((l,i) =>
      '<span><i style="background:'+pack.colors[i]+'"></i>'+l+(i===2?" (line)":" (bar)")+"</span>"
    ).join("")+'<span style="color:var(--meta)">Values in MT</span>';
  }
  function renderMovement(){ const pack = series[mode]; drawBarLine(movementCanvas, pack); renderLegend(pack); }
  document.getElementById("chartRM").addEventListener("click", () => {
    mode = "rm";
    document.getElementById("chartRM").setAttribute("aria-pressed","true");
    document.getElementById("chartFG").setAttribute("aria-pressed","false");
    renderMovement();
  });
  document.getElementById("chartFG").addEventListener("click", () => {
    mode = "fg";
    document.getElementById("chartFG").setAttribute("aria-pressed","true");
    document.getElementById("chartRM").setAttribute("aria-pressed","false");
    renderMovement();
  });

  const tip = document.createElement("div");
  tip.style.cssText = "position:fixed;z-index:90;pointer-events:none;background:var(--fg);color:var(--accent-on);padding:8px 10px;border-radius:8px;font:12px/1.4 var(--font-mono);opacity:0;transition:opacity .12s;max-width:220px";
  document.body.appendChild(tip);
  movementCanvas.addEventListener("mousemove", e => {
    const rect = movementCanvas.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const hit = (movementCanvas._hits||[]).find(h => x>=h.x && x<=h.x+h.w);
    if (!hit){ tip.style.opacity = 0; return; }
    const idx = months.indexOf(hit.month);
    const lines = hit.values.map((v,j) => {
      let ch = "";
      if (idx>0){ const prevV = Number(series[mode].data[j][idx-1]||0); const pct = prevV?((v.qty-prevV)/prevV*100):0; ch = " · "+(pct>=0?"+":"")+pct.toFixed(1)+"%"; }
      return v.label+": "+loc(v.qty, 2)+" MT"+ch;
    });
    tip.innerHTML = "<strong>"+hit.month+"</strong><br>"+lines.join("<br>");
    tip.style.opacity = 1;
    tip.style.left = Math.min(e.clientX+12, window.innerWidth-230)+"px";
    tip.style.top = (e.clientY+12)+"px";
  });
  movementCanvas.addEventListener("mouseleave", () => tip.style.opacity = 0);

  const yieldCanvas = document.getElementById("yieldChart");
  const yieldPts = (seriesRaw.yield || []).map(v => v == null ? null : Number(v));
  function drawYield(){
    const ctx = yieldCanvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    const cssW = yieldCanvas.parentElement.clientWidth;
    const cssH = yieldCanvas.parentElement.clientHeight;
    yieldCanvas.width = cssW*dpr; yieldCanvas.height = cssH*dpr;
    yieldCanvas.style.width = cssW+"px"; yieldCanvas.style.height = cssH+"px";
    ctx.setTransform(dpr,0,0,dpr,0,0);
    ctx.clearRect(0,0,cssW,cssH);
    const nums = yieldPts.filter(v => v != null);
    const pad = {t:20,r:16,b:32,l:40}; const w = cssW-pad.l-pad.r; const h = cssH-pad.t-pad.b;
    let min = 80, max = 100;
    if (nums.length){
      min = Math.floor(Math.min(...nums, 85) - 1);
      max = Math.ceil(Math.max(...nums, 85) + 1);
      if (max <= min) max = min + 2;
    }
    ctx.strokeStyle = PALETTE.grid; ctx.fillStyle = PALETTE.meta; ctx.font = '11px "SF Mono",ui-monospace,monospace';
    const steps = Math.max(1, max - min);
    for (let v = min; v <= max; v++){
      const y = pad.t+h*((max-v)/(max-min));
      ctx.beginPath(); ctx.moveTo(pad.l,y); ctx.lineTo(pad.l+w,y); ctx.stroke();
      ctx.textAlign = "right"; ctx.textBaseline = "middle"; ctx.fillText(v+"%", pad.l-8, y);
    }
    const n = Math.max(yieldPts.length, 2);
    ctx.strokeStyle = PALETTE.fg; ctx.lineWidth = 2; ctx.beginPath();
    let started = false;
    yieldPts.forEach((v,i) => {
      if (v == null) return;
      const x = pad.l+(w/(n-1))*i;
      const y = pad.t+h*((max-v)/(max-min));
      if (!started){ ctx.moveTo(x,y); started = true; } else ctx.lineTo(x,y);
    });
    ctx.stroke();
    ctx.fillStyle = PALETTE.fg;
    yieldPts.forEach((v,i) => {
      if (v == null) return;
      const x = pad.l+(w/(n-1))*i;
      const y = pad.t+h*((max-v)/(max-min));
      ctx.beginPath(); ctx.arc(x,y,3,0,Math.PI*2); ctx.fill();
    });
    ctx.fillStyle = PALETTE.meta; ctx.textAlign = "center"; ctx.textBaseline = "top";
    months.forEach((m,i) => ctx.fillText(m, pad.l+(w/Math.max(months.length-1,1))*i, pad.t+h+10));
  }

  renderMovement(); drawYield();
  window.addEventListener("resize", () => { renderMovement(); drawYield(); });
})();
