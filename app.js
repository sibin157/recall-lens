const byId = id => document.getElementById(id)
const number = value => value.toLocaleString("en-IN")
const offline = location.protocol === "file:"
const basic = {
  ingredient: "Spice mix", lot: "S17", affected_count: 1,
  runs: ["Morning", "Morning", "Afternoon", "Afternoon"].map((shift, i) => ({
    id: "R" + (i + 1), lot: "F" + (101 + i), shift
  })),
  shipments: ["Kochi", "Chennai", "Bengaluru", "Hyderabad"].map((destination, i) => ({
    id: "D" + (i + 1), destination, packets: 2500, candidates: ["R" + (i + 1)]
  }))
}
let state
let isDemo = false
let auth
let accessToken
let pending = false
let activeRecord
let draft
let comparison = 0
let focusShipment
let picture

function element(tag, text, className) {
  const node = document.createElement(tag)
  if (text !== undefined) node.textContent = text
  if (className) node.className = className
  return node
}

function button(label, className, action) {
  const node = element("button", label, className)
  node.type = "button"
  node.onclick = action
  return node
}

function recordName(record) {
  if (record === "mixer") return "Mixer log"
  if (record === "shift") return "Shift log"
  return "Dispatch " + record.slice(9)
}

function answer(values) {
  return values ? values.join(" + ") : "Unreadable"
}

function clearSession() {
  sessionStorage.removeItem("recallToken")
  sessionStorage.removeItem("recallCase")
}

async function requestCase(url, body, download = false) {
  const headers = {}
  if (accessToken) headers.Authorization = "Bearer " + accessToken
  const form = body instanceof FormData
  if (body && !form) headers["Content-Type"] = "application/json"
  const options = { headers }
  if (body) {
    options.method = "POST"
    options.body = form ? body : JSON.stringify(body)
  }
  const response = await fetch(url, options)
  if (response.status === 401 && auth) {
    clearSession()
    location.reload()
    throw new Error("Sign in again to continue.")
  }
  if (download && response.ok) return response.blob()
  const data = await response.json()
  if (!response.ok) throw new Error(data.details?.[0]?.msg || data.error)
  return data
}

async function runAction(action, errorId = "service-error") {
  if (pending) return
  pending = true
  const errorBox = byId(errorId)
  errorBox.textContent = ""
  errorBox.hidden = true
  try {
    await action()
  } catch (error) {
    errorBox.hidden = false
    errorBox.textContent = error.message
  } finally {
    pending = false
  }
}

function showLog(open) {
  byId("dashboard").hidden = open
  byId("log").hidden = !open
  byId("investigation").setAttribute("aria-pressed", !open)
  byId("evidence").setAttribute("aria-pressed", open)
  if (!open) drawLinks()
}

function localSnapshot(input, events) {
  const evidence = events.map(event => event.entry)
  const runs = input.runs.map(run => ({
    ...run, packets: input.shipments.filter(s => s.candidates[0] === run.id)
      .reduce((sum, s) => sum + s.packets, 0)
  }))
  const solved = solve(runs, input.affected_count, evidence.map(entry => ({
    type: entry.record, values: entry.values
  })))
  const histories = solved.histories.map(history => ({
    affected_runs: Object.fromEntries(history.runs.map(run => [run.id, null])),
    origins: Object.fromEntries(input.shipments.map(s => [s.id, s.candidates[0]])),
    exposed_shipments: input.shipments.filter(s => history.answers.mixer.includes(s.candidates[0])).map(s => s.id)
  }))
  const distribution = input.shipments.filter(s => solved.scope.some(run => run.id === s.candidates[0])).map(s => {
    const included = histories.find(h => h.exposed_shipments.includes(s.id))
    const excluded = histories.find(h => !h.exposed_shipments.includes(s.id))
    return { ...s, possible_origins: s.candidates, exposure: excluded ? "possible" : "confirmed",
      included_witness: included, excluded_witness: excluded }
  })
  const ranking = solved.ranking.map(row => ({
    record: row.type, worst_packets: row.worst, guaranteed_reduction: row.reduction, outcomes: row.outcomes
  }))
  return { case: input, evidence, events, revision: events.length, result: {
    distribution, ranking, histories, history_count: histories.length, packets_in_scope: solved.total
  }}
}

function accept(data, demo = isDemo) {
  state = data
  isDemo = demo
  comparison = 0
  focusShipment = null
  if (!offline) sessionStorage.setItem("recallCase", JSON.stringify({ id: data.id, demo }))
  render()
}

async function start(input, demo = false) {
  const data = offline ? localSnapshot(input, []) : await requestCase("/api/cases", input)
  accept(data, demo)
  showLog(false)
}

function startDemo() {
  return runAction(async () => {
    const input = offline ? basic : await requestCase("/examples/ambiguous-dispatch.json")
    await start(input, true)
  })
}

function render() {
  const { case: input, result, evidence } = state
  const resolved = result.distribution.every(s => s.exposure === "confirmed")
  const total = input.shipments.reduce((sum, s) => sum + s.packets, 0)
  byId("case-label").textContent = isDemo ? "Openverse   /   Demo investigation" : "Investigation   /   " + input.lot
  byId("title").textContent = input.ingredient + " · Lot " + input.lot
  byId("summary").textContent = input.consumed_grams
    ? number(input.consumed_grams) + " g consumed · " + input.runs.length + " production runs"
    : input.affected_count + " of " + input.runs.length + " runs used the lot"
  byId("reset").textContent = isDemo ? "Reset demo" : "Start demo"
  byId("entries").textContent = evidence.length
  byId("status").textContent = resolved ? "Scope confirmed" : "Under investigation"
  byId("status").classList.toggle("resolved", resolved)
  byId("packets").textContent = number(result.packets_in_scope)
  byId("shipments").textContent = result.distribution.length
  byId("histories").textContent = number(result.history_count)
  const excluded = total - result.packets_in_scope
  byId("scope-note").textContent = resolved && result.history_count > 1
    ? "All " + number(result.history_count) + " histories agree on exposure. Other shipment origins can still differ."
    : excluded ? number(excluded) + " packets ruled out · " + number(total) + " originally shipped"
    : "All " + number(total) + " packets are in scope. Select a destination to compare its histories."
  renderMap()
  renderRanking(resolved)
  renderPaths()
  renderLog()
  const table = byId("rows")
  table.replaceChildren()
  for (const shipment of result.distribution) {
    const tr = element("tr")
    const origins = shipment.possible_origins
    const lots = input.runs.filter(r => origins.includes(r.id)).map(r => r.lot)
    const cells = [shipment.id, origins.join(" / "), lots.join(" / "), shipment.destination,
      number(shipment.packets), shipment.exposure === "confirmed" ? "Confirmed" : "Possible"]
    cells.forEach((value, i) => tr.append(element("td", value, i === 5 ? shipment.exposure : "")))
    table.append(tr)
  }
}

function renderMap() {
  const { case: input, result } = state
  byId("origin-lot").textContent = input.lot
  byId("stock").textContent = input.consumed_grams ? number(input.consumed_grams) + " g" : "Suspect lot"
  const runs = byId("runs")
  const destinations = byId("destinations")
  runs.replaceChildren()
  destinations.replaceChildren()
  const affected = new Set(result.distribution.flatMap(s => s.possible_origins))
  for (const run of input.runs) {
    const node = element("div", undefined, "node run")
    node.classList.toggle("inactive", !affected.has(run.id))
    node.append(element("strong", run.id), element("small", run.lot + " · " + run.shift))
    runs.append(node)
  }
  for (const shipment of input.shipments) {
    const row = result.distribution.find(s => s.id === shipment.id)
    const node = button("", "node destination", () => {
      focusShipment = row
      renderPaths()
      byId("route-title").scrollIntoView({ block: "center", behavior: "smooth" })
    })
    node.disabled = !row
    node.classList.toggle("inactive", !row)
    node.classList.toggle("confirmed", row?.exposure === "confirmed")
    const caption = shipment.id + " · " + number(shipment.packets) + " pkts"
    node.append(element("strong", shipment.destination), element("small", caption))
    destinations.append(node)
  }
  drawLinks()
}

function drawLinks() {
  if (!state || byId("dashboard").hidden) return
  const svg = byId("connections")
  svg.replaceChildren()
  const canvas = svg.getBoundingClientRect()
  const runs = [...byId("runs").children]
  const destinations = [...byId("destinations").children]
  function link(from, to, style) {
    const a = from.getBoundingClientRect()
    const b = to.getBoundingClientRect()
    const x = a.right - canvas.left
    const y = a.top + a.height / 2 - canvas.top
    const end = b.left - canvas.left
    const target = b.top + b.height / 2 - canvas.top
    const mid = (x + end) / 2
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path")
    path.setAttribute("d", "M" + x + " " + y + " C" + mid + " " + y + " " + mid + " " + target + " " + end + " " + target)
    path.setAttribute("class", style)
    svg.append(path)
  }
  const { case: input, result } = state
  const certainRuns = new Set()
  for (const entry of state.evidence) {
    if (!entry.record.startsWith("dispatch:") || !entry.values) continue
    const id = entry.record.slice(9)
    if (result.distribution.some(s => s.id === id)) continue
    const run = runs[input.runs.findIndex(r => r.id === entry.values[0])]
    const destination = destinations[input.shipments.findIndex(s => s.id === id)]
    link(run, destination, "verified-other")
  }
  for (const shipment of result.distribution) {
    const index = input.shipments.findIndex(s => s.id === shipment.id)
    for (const origin of shipment.possible_origins) {
      const run = runs[input.runs.findIndex(r => r.id === origin)]
      const confirmed = shipment.exposure === "confirmed" && shipment.possible_origins.length === 1
      if (confirmed) certainRuns.add(run)
      link(run, destinations[index], confirmed ? "solid" : "possible-link")
    }
  }
  for (const run of runs) {
    if (!run.classList.contains("inactive")) {
      link(byId("origin-lot").parentElement, run, certainRuns.has(run) ? "solid" : "possible-link")
    }
  }
}
new ResizeObserver(drawLinks).observe(byId("map"))

function renderRanking(resolved) {
  const { ranking, two_step_plan: plan, packets_in_scope: total } = state.result
  const box = byId("ranking")
  const strategy = byId("plan")
  box.replaceChildren()
  strategy.replaceChildren()
  strategy.hidden = true
  byId("missing").textContent = resolved ? "Complete" : ranking.length + " missing"
  if (resolved || !ranking.length) {
    box.append(element("h3", resolved ? "Distribution list ready" : "No more records available"))
    box.append(element("p", resolved
      ? "Every remaining shipment contains the lot in all feasible histories. Review and export the list."
      : "Keep all possible shipments in scope until more evidence is available."))
    if (resolved) {
      const explanation = state.result.distribution.map(explainCapacity).find(Boolean)
      if (explanation) box.append(element("p", explanation, "inference"))
      box.append(button("Export distribution list", "primary", () => byId("export").click()))
    }
    return
  }
  const recommended = plan && plan.worst_packets < ranking[0].worst_packets
    ? ranking.find(r => r.record === plan.first_record) : ranking[0]
  const best = recommended.guaranteed_reduction
  box.append(element("div", best || plan?.worst_packets < total ? "Retrieve first" : "No guaranteed reduction", "eyebrow"))
  box.append(element("h3", recordName(recommended.record)))
  box.append(element("strong", "−" + number(best) + " packets", "reduction"))
  box.append(element("p", "Guaranteed reduction · At most " + number(recommended.worst_packets) + " left"))
  const outcomes = element("details")
  outcomes.append(element("summary", "View " + recommended.outcomes.length + " possible outcomes"))
  for (const item of recommended.outcomes) {
    outcomes.append(element("div", answer(item.values) + " → " + number(item.packets) + " packets"))
  }
  const label = recommended.record.startsWith("dispatch:") ? recordName(recommended.record) : recordName(recommended.record).toLowerCase()
  box.append(outcomes, button(offline ? "Enter record" : "Scan " + label,
    "primary", () => openRecord(recommended.record)))
  const alternatives = ranking.filter(r => r !== recommended)
  if (alternatives.length) {
    const other = element("details", undefined, "alternatives")
    other.append(element("summary", "Other records (" + alternatives.length + ")"))
    for (const item of alternatives) {
      other.append(button(recordName(item.record) + " · −" + number(item.guaranteed_reduction), "plain",
        () => openRecord(item.record)))
    }
    box.append(other)
  }
  if (!plan || plan.worst_packets >= recommended.worst_packets) return
  strategy.hidden = false
  const head = element("div", undefined, "plan-head")
  head.append(element("h2", "Two-record plan"), element("strong", "At most " + number(plan.worst_packets) + " packets left"))
  const branches = element("div", undefined, "branches")
  for (const branch of plan.branches) {
    const line = element("div")
    line.append(element("span", recordName(plan.first_record) + " → " + answer(branch.values)),
      element("strong", branch.next_record ? "Then check " + recordName(branch.next_record) : "No further reduction"))
    branches.append(line)
  }
  strategy.append(head, branches)
}

function explainCapacity(shipment) {
  const { case: input, evidence } = state
  if (shipment.possible_origins.length !== 1 || shipment.candidates?.length !== 2) return
  const alternate = shipment.candidates.find(id => id !== shipment.possible_origins[0])
  const run = input.runs.find(r => r.id === alternate)
  if (!run?.capacity) return
  const other = evidence.find(e => e.record.startsWith("dispatch:") && e.values?.[0] === alternate)
  if (!other) return
  const dispatched = input.shipments.find(s => s.id === other.record.slice(9))
  if (dispatched.packets + shipment.packets <= run.capacity) return
  return dispatched.id + " used " + alternate + " for " + number(dispatched.packets) +
    " packets. That leaves too little capacity for " + shipment.id + ", so " +
    shipment.destination + " must have received " + shipment.possible_origins[0] + "."
}

function renderPaths() {
  const { case: input, result } = state
  const box = byId("paths")
  box.replaceChildren()
  const histories = focusShipment
    ? [focusShipment.included_witness, focusShipment.excluded_witness].filter(Boolean)
    : offline ? [result.histories[comparison], result.histories[(comparison + 1) % result.history_count]] : result.histories
  if (!focusShipment && offline && result.history_count === 1) histories.pop()
  const agreement = histories.length === 2 && histories[0].exposed_shipments.join() === histories[1].exposed_shipments.join()
  byId("route-title").textContent = focusShipment ? "Why " + focusShipment.destination + " is in scope"
    : histories.length === 1 ? "Identified route" : agreement ? "Two histories, same exposure" : "Competing histories"
  byId("next").hidden = !focusShipment && result.history_count < 3
  byId("next").textContent = focusShipment ? "All histories" : "Next comparison →"
  histories.forEach((history, index) => {
    const group = element("div", undefined, "path")
    const title = focusShipment ? (index ? "Without exposure" : "With exposure") : "History " + (index ? "B" : "A")
    group.append(element("h3", title))
    for (const id of history.exposed_shipments) {
      const shipment = input.shipments.find(s => s.id === id)
      const run = input.runs.find(r => r.id === history.origins[id])
      const route = element("div", undefined, "route")
      for (const step of [input.lot, run.id, run.lot, id, shipment.destination]) route.append(element("span", step))
      group.append(route)
    }
    if (!history.exposed_shipments.length) group.append(element("p", "No shipments exposed in this history."))
    if (agreement) {
      const other = input.shipments.filter(s => !history.exposed_shipments.includes(s.id))
      group.append(element("p", other.map(s => s.id + " from " + history.origins[s.id]).join(" · ")))
    }
    if (focusShipment) {
      const origin = history.origins[focusShipment.id]
      group.append(element("p", focusShipment.id + " shipped from " + origin + " · " +
        (history.exposed_shipments.includes(focusShipment.id) ? "Lot present" : "Lot absent")))
    }
    box.append(group)
  })
}

function renderLog() {
  const box = byId("timeline")
  box.replaceChildren()
  if (!state.events.length) box.append(element("p", "No evidence recorded yet.", "message"))
  for (const event of state.events) {
    const row = element("div", undefined, "log-row")
    const name = event.action === "undo" ? "Entry undone" : recordName(event.entry.record)
    row.append(element("h3", name))
    if (event.entry) row.append(element("span", answer(event.entry.values)))
    if (event.source) {
      const source = element("details")
      source.append(element("summary", event.source.engine + " · Reviewed"),
        element("p", event.source.fields.join(" · ")), element("small", "SHA-256 " + event.source.sha256))
      row.append(source)
    }
    row.append(element("small", new Date(event.time).toLocaleString("en-IN")))
    box.append(row)
  }
  if (state.evidence.length) box.append(button("Undo latest entry", "outline", () => runAction(async () => {
    const updated = offline ? localSnapshot(state.case, state.events.slice(0, -1))
      : await requestCase("/api/cases/" + state.id + "/undo", { revision: state.revision })
    accept(updated)
  })))
}

function openRecord(record) {
  activeRecord = record
  if (offline) return openManual()
  draft = null
  byId("scan-title").textContent = recordName(record)
  byId("scan-instructions").textContent = record === "mixer" ? "Find the lot and every run that used it."
    : record === "shift" ? "Find the lot and every shift that used it."
      : "Find the dispatch ID and its source run."
  byId("scan-status").textContent = ""
  byId("scan-error").textContent = ""
  byId("image").value = ""
  byId("upload-options").hidden = false
  byId("scan-view").hidden = true
  byId("approve").hidden = true
  const samples = byId("samples")
  samples.replaceChildren()
  const file = record.startsWith("dispatch:") ? record.slice(9) : record
  if (isDemo && ["mixer", "shift", "D1", "D3"].includes(file)) {
    samples.append(button("Scan demo sheet", "primary", () => scanImage("/examples/" + file + ".jpg")))
    if (file === "mixer") samples.append(button("Try wrong lot", "plain", () => scanImage("/examples/other.jpg")))
  }
  byId("scan-dialog").showModal()
}

async function scanImage(input) {
  return runAction(async () => {
    draft = null
    byId("approve").hidden = true
    byId("scan-status").textContent = "Reading the sheet with RapidOCR…"
    byId("scan-view").hidden = true
    const blob = typeof input === "string" ? await requestCase(input, null, true) : input
    if (picture) URL.revokeObjectURL(picture)
    picture = URL.createObjectURL(blob)
    byId("photo-img").src = picture
    const form = new FormData()
    form.append("record", activeRecord)
    form.append("revision", state.revision)
    form.append("image", blob, "record.jpg")
    const data = await requestCase("/api/cases/" + state.id + "/scan", form)
    const photo = byId("photo")
    photo.querySelectorAll(".box").forEach(node => node.remove())
    const reading = byId("reading")
    reading.replaceChildren(element("div", "AI extraction · RapidOCR", "eyebrow"))
    for (const line of data.lines.filter(l => l.matched)) {
      const box = element("div", undefined, "box")
      const [left, top, width, height] = line.box.map(value => value * 100 + "%")
      Object.assign(box.style, { left, top, width, height })
      photo.append(box)
      reading.append(element("strong", line.text), element("small", Math.round(line.score * 100) + "% text match"))
    }
    reading.append(element("p", "Verify both fields against the sheet before applying."))
    byId("scan-view").hidden = false
    byId("upload-options").hidden = true
    byId("scan-status").textContent = impact(data.preview)
    draft = { record: activeRecord, values: data.values, revision: state.revision, receipt: data.receipt }
    byId("approve").hidden = false
  }, "scan-error").finally(() => {
    if (!draft) byId("scan-status").textContent = ""
  })
}

function impact(preview) {
  const removed = state.result.packets_in_scope - preview.packets_in_scope
  const destinations = preview.distribution.map(s => s.destination).join(", ")
  return number(removed) + " packets would leave scope. " + number(preview.packets_in_scope) +
    " would remain" + (destinations ? " in " + destinations : "") + "."
}

function openManual() {
  byId("scan-dialog").close()
  byId("record-title").textContent = recordName(activeRecord)
  const shift = activeRecord === "shift"
  const dispatch = activeRecord.startsWith("dispatch:")
  byId("instructions").textContent = dispatch ? "Select the source run for this shipment."
    : "Select every " + (shift ? "shift" : "run") + " listed for " + state.case.lot + " in the complete log."
  byId("error").textContent = ""
  byId("preview-result").textContent = ""
  byId("preview").hidden = byId("unreadable").hidden = offline
  const shipment = dispatch && state.case.shipments.find(s => s.id === activeRecord.slice(9))
  const choices = shift ? [...new Set(state.case.runs.map(run => run.shift))].sort()
    : shipment?.candidates || state.case.runs.map(run => run.id)
  byId("options").replaceChildren(...choices.map(value => {
    const label = element("label")
    const input = element("input")
    input.type = dispatch ? "radio" : "checkbox"
    input.name = "selection"
    input.value = value
    label.append(input, value)
    return label
  }))
  byId("record-dialog").showModal()
}

function selection() {
  const values = Array.from(document.querySelectorAll("#options input:checked"), input => input.value)
  return { record: activeRecord, revision: state.revision, values }
}

async function apply(entry, dialog) {
  const updated = offline ? localSnapshot(state.case, [...state.events, {
    action: "apply", entry, time: new Date().toISOString()
  }]) : await requestCase("/api/cases/" + state.id + "/evidence", entry)
  accept(updated)
  byId(dialog).close()
}

byId("image").onchange = event => {
  if (event.target.files[0]) scanImage(event.target.files[0])
}
byId("manual").onclick = openManual
byId("approve").onclick = () => runAction(() => apply(draft, "scan-dialog"), "scan-error")
byId("options").onchange = () => {
  byId("preview-result").textContent = ""
  byId("error").textContent = ""
}
byId("preview").onclick = () => runAction(async () => {
  const entry = selection()
  const data = await requestCase("/api/cases/" + state.id + "/preview", entry)
  if (JSON.stringify(entry) === JSON.stringify(selection())) byId("preview-result").textContent = impact(data.result)
}, "error")
byId("unreadable").onclick = () => runAction(() => apply({ ...selection(), values: null }, "record-dialog"), "error")
byId("record-form").onsubmit = event => {
  event.preventDefault()
  runAction(() => apply(selection(), "record-dialog"), "error")
}

function parseCase(form) {
  const data = new FormData(form)
  const ingredient = data.get("ingredient").trim()
  const lot = data.get("lot").trim()
  const affected_count = Number(data.get("count"))
  if (!ingredient || !lot) throw new Error("Enter the ingredient and lot ID.")
  const runs = new Map()
  const shipments = []
  for (const [i, line] of data.get("data").trim().split(/\r?\n/).entries()) {
    if (!line.trim()) continue
    const fields = line.split(",").map(value => value.trim())
    const [id, shift, finished, destination, quantity] = fields
    const packets = Number(quantity)
    if (fields.length !== 5 || fields.some(v => !v) || !/^\d+$/.test(quantity) || packets < 1 || !Number.isSafeInteger(packets)) {
      throw new Error("Check line " + (i + 1) + ". Use five fields and a positive whole packet count.")
    }
    if (!runs.has(id)) runs.set(id, { id, shift, lot: finished })
    const run = runs.get(id)
    if (run.shift !== shift || run.lot !== finished) throw new Error("Check the shift and finished lot for " + id + ".")
    shipments.push({ id: "D" + (shipments.length + 1), candidates: [id], destination, packets })
  }
  return { ingredient, lot, affected_count, runs: [...runs.values()], shipments }
}

byId("case-form").onsubmit = event => {
  event.preventDefault()
  runAction(async () => {
    await start(parseCase(event.target))
    byId("case-dialog").close()
  }, "case-error")
}
byId("import-case").onchange = event => runAction(async () => {
  const file = event.target.files[0]
  if (!file) return
  if (file.size > 128 * 1024) throw new Error("Use a case file under 128 KB.")
  await start(JSON.parse(await file.text()))
  byId("case-dialog").close()
}, "case-error")

byId("export").onclick = () => runAction(async () => {
  if (!state) return
  let blob
  if (!offline) {
    blob = await requestCase("/api/cases/" + state.id + "/distribution.csv", null, true)
  } else {
    const rows = [["Ingredient", "Ingredient lot", "Run", "Finished lot", "Destination", "Packets", "Exposure"]]
    for (const row of state.result.distribution) {
      const run = state.case.runs.find(r => r.id === row.possible_origins[0])
      rows.push([state.case.ingredient, state.case.lot, run.id, run.lot, row.destination, row.packets, row.exposure])
    }
    const quote = value => {
      const text = String(value)
      const prefix = /^[=+@\-\t\r\n]/.test(text) ? "'" : ""
      return '"' + prefix + text.replaceAll('"', '""') + '"'
    }
    blob = new Blob(["\ufeff", rows.map(row => row.map(quote).join(",")).join("\r\n")], { type: "text/csv;charset=utf-8" })
  }
  const link = element("a")
  link.href = URL.createObjectURL(blob)
  link.download = "recall-lens-distribution.csv"
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 1000)
})

byId("investigation").onclick = () => showLog(false)
byId("evidence").onclick = () => showLog(true)
byId("next").onclick = () => runAction(async () => {
  if (focusShipment) {
    focusShipment = null
    renderPaths()
    return
  }
  const next = (comparison + 1) % state.result.history_count
  if (!offline) accept(await requestCase("/api/cases/" + state.id + "?offset=" + next))
  comparison = next
  renderPaths()
})
byId("new").onclick = () => {
  byId("case-error").textContent = ""
  byId("import-case").value = ""
  byId("case-dialog").showModal()
}
byId("library").hidden = byId("import-label").hidden = offline
byId("library").onclick = () => runAction(async () => {
  const data = await requestCase("/api/cases")
  const box = byId("saved-cases")
  box.replaceChildren()
  for (const item of data.cases) {
    const label = item.ingredient + " · " + item.lot + " · " + new Date(item.created_at).toLocaleString("en-IN")
    box.append(button(label, "outline", () => runAction(async () => {
      accept(await requestCase("/api/cases/" + item.id), false)
      byId("case-library").close()
      showLog(false)
    }, "library-error")))
  }
  byId("case-library").showModal()
})
byId("reset").onclick = startDemo
for (const cancel of document.querySelectorAll(".cancel")) cancel.onclick = () => cancel.closest("dialog").close()
byId("sign-out").onclick = () => {
  clearSession()
  location.reload()
}
byId("login-form").onsubmit = event => {
  event.preventDefault()
  runAction(async () => {
    const credentials = Object.fromEntries(new FormData(event.target))
    const response = await fetch(auth.url + "/auth/v1/token?grant_type=password", {
      method: "POST", redirect: "error",
      headers: { apikey: auth.key, "Content-Type": "application/json" },
      body: JSON.stringify(credentials)
    })
    if (!response.ok) throw new Error("Sign-in failed. Check your account details.")
    const session = await response.json()
    if (!session.access_token) throw new Error("No access token returned.")
    event.target.reset()
    sessionStorage.setItem("recallToken", session.access_token)
    location.reload()
  }, "login-error")
}

runAction(async () => {
  if (offline) return start(basic, true)
  auth = (await requestCase("/api/config")).supabase
  if (auth) {
    accessToken = sessionStorage.getItem("recallToken")
    if (!accessToken) {
      byId("sign-in").addEventListener("cancel", event => event.preventDefault())
      byId("sign-in").showModal()
      return
    }
    byId("sign-out").hidden = false
  }
  const saved = JSON.parse(sessionStorage.getItem("recallCase"))
  if (!saved) return start(await requestCase("/examples/ambiguous-dispatch.json"), true)
  accept(await requestCase("/api/cases/" + saved.id), saved.demo)
})
