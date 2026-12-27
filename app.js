const byId = id => document.getElementById(id)
const number = value => Number(value || 0).toLocaleString("en-IN")
const SVG_NS = "http://www.w3.org/2000/svg"

const FALLBACK_SCENARIOS = [
  {
    id: "spice-mix-s17",
    name: "Spice Mix · Lot S17 (Mixer vs. Shift)",
    subtitle: "4 runs · 10,000 packets · PRD Baseline Example",
    description: "Exactly one of four runs used contaminated spice lot S17. Mixer log narrows to 2,500 packets vs. Shift log's 5,000.",
    case: {
      scenario_id: "spice-mix-s17",
      title: "Spice Mix · Lot S17",
      factory: "Kochi Packaging Unit #1",
      ingredient: "Spice mix",
      lot: "S17",
      affected_count: 1,
      retrieval_times: { mixer: 15, shift: 15 },
      runs: [
        { id: "R1", shift: "Morning", lot: "F101", mixer_id: "MX-1" },
        { id: "R2", shift: "Morning", lot: "F102", mixer_id: "MX-2" },
        { id: "R3", shift: "Afternoon", lot: "F103", mixer_id: "MX-1" },
        { id: "R4", shift: "Afternoon", lot: "F104", mixer_id: "MX-2" }
      ],
      shipments: [
        { id: "D1", destination: "Kochi", packets: 2500, candidates: ["R1"] },
        { id: "D2", destination: "Chennai", packets: 2500, candidates: ["R2"] },
        { id: "D3", destination: "Bengaluru", packets: 2500, candidates: ["R3"] },
        { id: "D4", destination: "Hyderabad", packets: 2500, candidates: ["R4"] }
      ]
    }
  },
  {
    id: "mustard-oil-m42",
    name: "Mustard Oil · Lot M42 (Time-Weighted Showcase)",
    subtitle: "6 runs · 18,000 packets · 5 min ERP vs. 45 min Cold-Storage Binder",
    description: "Cold-storage Mixer Binder takes 45 min vs. 5 min Digital ERP Shift Export. Time-weighted minimax prioritizes packets narrowed per minute.",
    case: {
      scenario_id: "mustard-oil-m42",
      title: "Cold-Pressed Mustard Oil · Lot M42",
      factory: "Jaipur Bottling Plant #2",
      ingredient: "Cold-pressed mustard oil",
      lot: "M42",
      affected_count: 1,
      retrieval_times: { mixer: 45, shift: 5 },
      record_labels: { mixer: "Cold-Storage Paper Mixer Binder", shift: "Digital ERP Shift Export" },
      runs: [
        { id: "R1", shift: "Morning", lot: "MO-201", mixer_id: "PRESS-A" },
        { id: "R2", shift: "Morning", lot: "MO-202", mixer_id: "PRESS-B" },
        { id: "R3", shift: "Afternoon", lot: "MO-203", mixer_id: "PRESS-A" },
        { id: "R4", shift: "Afternoon", lot: "MO-204", mixer_id: "PRESS-B" },
        { id: "R5", shift: "Night", lot: "MO-205", mixer_id: "PRESS-A" },
        { id: "R6", shift: "Night", lot: "MO-206", mixer_id: "PRESS-B" }
      ],
      shipments: [
        { id: "D1", destination: "Jaipur", packets: 3000, candidates: ["R1"] },
        { id: "D2", destination: "Lucknow", packets: 3000, candidates: ["R2"] },
        { id: "D3", destination: "New Delhi", packets: 3000, candidates: ["R3"] },
        { id: "D4", destination: "Kanpur", packets: 3000, candidates: ["R4"] },
        { id: "D5", destination: "Bhopal", packets: 3000, candidates: ["R5"] },
        { id: "D6", destination: "Indore", packets: 3000, candidates: ["R6"] }
      ]
    }
  }
]

let scenarios = FALLBACK_SCENARIOS
let currentCase = FALLBACK_SCENARIOS[0].case
let evidence = []
let result
let comparison = 0
let activeRecord
let rankMode = "priority"
let historyView = "both"
const offline = location.protocol === "file:"
let storedCase
let pending = false
let auth
let accessToken
let advState = null
let latestNotice = null
let extractedPaperwork = null
let draft
let picture

function element(tag, text, className) {
  const node = document.createElement(tag)
  if (text !== undefined) node.textContent = text
  if (className) node.className = className
  return node
}

function svgEl(tag, attrs = {}, text) {
  const node = document.createElementNS(SVG_NS, tag)
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== undefined && v !== null) node.setAttribute(k, String(v))
  }
  if (text !== undefined) node.textContent = text
  return node
}

function button(label, className, action) {
  const node = element("button", label, className)
  node.type = "button"
  node.onclick = action
  return node
}

function recordDisplayName(record) {
  if (currentCase.record_labels && currentCase.record_labels[record]) return currentCase.record_labels[record]
  if (record === "mixer") return "Mixer log"
  if (record === "shift") return "Shift log"
  if (record.startsWith("dispatch:")) return "Dispatch · " + record.slice(9)
  return record
}

function offlineConvertCase(rawCase) {
  const runs = rawCase.runs.map(run => {
    const dispatches = rawCase.shipments
      .filter(s => (s.candidates || [rawCase.runs[0].id])[0] === run.id)
      .map(s => ({ city: s.destination, packets: s.packets, id: s.id }))
    return {
      ...run,
      dispatches,
      packets: dispatches.reduce((sum, d) => sum + d.packets, 0)
    }
  })
  return { ingredient: rawCase.ingredient, lot: rawCase.lot, count: rawCase.affected_count || 1, runs }
}

function fromOfflineSolve(rawCase, ev) {
  const simple = offlineConvertCase(rawCase)
  const solved = solve(simple.runs, simple.count, ev.filter(entry => entry.values))
  const totalAll = rawCase.shipments.reduce((s, sh) => s + sh.packets, 0)
  const distribution = []
  const cleared = []
  for (const sh of rawCase.shipments) {
    const cand = (sh.candidates || [rawCase.runs[0].id])[0]
    const runObj = simple.runs.find(r => r.id === cand)
    const count = solved.appearances.get(runObj) || 0
    if (count > 0) {
      distribution.push({
        ...sh,
        exposure: count === solved.histories.length ? "confirmed" : "possible",
        possible_origins: [cand],
        included_witness: { affected_runs: { [cand]: null }, origins: { [sh.id]: cand }, exposed_shipments: [sh.id] },
        excluded_witness: null
      })
    } else {
      cleared.push(sh)
    }
  }
  const ranking = solved.ranking.map(r => {
    const t = (rawCase.retrieval_times && rawCase.retrieval_times[r.type]) || 10
    return {
      record: r.type,
      label: recordDisplayName(r.type),
      retrieval_time_min: t,
      worst_packets: r.worst,
      guaranteed_reduction: r.reduction,
      priority_score: Number((r.reduction / t).toFixed(2)),
      outcomes: r.outcomes.map(o => ({ ...o, histories: 1 }))
    }
  })
  if (rankMode === "priority") {
    ranking.sort((a, b) => b.priority_score - a.priority_score || a.worst_packets - b.worst_packets)
  } else {
    ranking.sort((a, b) => a.worst_packets - b.worst_packets || a.retrieval_time_min - b.retrieval_time_min)
  }
  const histories = solved.histories.map(h => {
    const affected_runs = Object.fromEntries(h.runs.map(r => [r.id, null]))
    const origins = Object.fromEntries(rawCase.shipments.map(s => [s.id, (s.candidates || [rawCase.runs[0].id])[0]]))
    const exposed_shipments = rawCase.shipments.filter(s => origins[s.id] in affected_runs).map(s => s.id)
    return { affected_runs, origins, exposed_shipments }
  })
  const makeFlow = (h, label) => ({
    label,
    ...h,
    flow_graph: {
      ingredient: rawCase.ingredient,
      batch_lot: rawCase.lot,
      runs: Object.keys(h.affected_runs).map(id => {
        const r = rawCase.runs.find(x => x.id === id)
        return { id, shift: r.shift, finished_lot: r.lot, mixer_id: r.mixer_id || null, grams: null }
      }),
      shipments: h.exposed_shipments.map(sid => {
        const s = rawCase.shipments.find(x => x.id === sid)
        const r = rawCase.runs.find(x => x.id === h.origins[sid])
        return { id: sid, origin_run: h.origins[sid], destination: s.destination, packets: s.packets, finished_lot: r.lot }
      })
    }
  })
  const first = histories[comparison % histories.length]
  const second = histories.length > 1 ? histories[(comparison + 1) % histories.length] : null
  const competing_histories = [first && makeFlow(first, "History A"), second && makeFlow(second, "History B")].filter(Boolean)
  return {
    solver_engine: "Offline Exact JS",
    rank_mode: rankMode,
    history_count: histories.length,
    packets_in_scope: solved.total,
    total_packets: totalAll,
    packets_spared: totalAll - solved.total,
    distribution,
    cleared_shipments: cleared,
    histories: [first, second].filter(Boolean),
    competing_histories,
    ranking,
    two_step_plan: null
  }
}

async function requestJson(url, body, download = false) {
  const headers = {}
  if (accessToken) headers.Authorization = "Bearer " + accessToken
  if (body && !(body instanceof FormData)) headers["Content-Type"] = "application/json"
  const response = await fetch(url, {
    method: body ? "POST" : "GET",
    headers,
    body: body ? (body instanceof FormData ? body : JSON.stringify(body)) : undefined
  })
  if (response.status === 401 && auth) {
    clearSession()
    location.reload()
    throw new Error("Sign in again to continue.")
  }
  if (download && response.ok) return response.blob()
  const data = await response.json()
  if (!response.ok) throw new Error(data.details?.[0]?.msg || data.error || "Request failed")
  return data
}

function acceptCase(data) {
  storedCase = data
  currentCase = data.case
  evidence = data.evidence.map(entry => ({ type: entry.record, values: entry.values }))
  result = data.result
  sessionStorage.setItem("recallCase", JSON.stringify({ id: data.id }))
  renderScenarioBar()
  render()
}

async function runAction(action, errorId = "service-error") {
  if (pending) return
  pending = true
  const errorBox = byId(errorId)
  if (errorBox) {
    errorBox.textContent = ""
    errorBox.hidden = true
  }
  try {
    await action()
  } catch (error) {
    if (errorBox) {
      errorBox.hidden = false
      errorBox.textContent = error.message
    }
  } finally {
    pending = false
  }
}

function switchTab(tab) {
  const tabs = {
    investigation: ["dashboard", "case-heading", "scenario-bar"],
    evidence: ["log", "case-heading"],
    adversarial: ["adversarial-view"],
    benchmark: ["benchmark-view"]
  }
  const showIds = new Set(tabs[tab])
  for (const id of ["dashboard", "log", "adversarial-view", "benchmark-view", "case-heading", "scenario-bar"]) {
    byId(id).hidden = !showIds.has(id)
  }
  byId("investigation").setAttribute("aria-pressed", tab === "investigation")
  byId("evidence").setAttribute("aria-pressed", tab === "evidence")
  if (tab === "investigation") drawLinks()
  byId("adversarial-tab").setAttribute("aria-pressed", tab === "adversarial")
  byId("benchmark-tab").setAttribute("aria-pressed", tab === "benchmark")
}

function renderScenarioBar() {
  const picker = byId("scenario")
  picker.replaceChildren(...scenarios.map(sc => new Option(sc.name.split(" (")[0], sc.id)))
  if (!scenarios.some(sc => sc.id === currentCase.scenario_id)) picker.add(new Option("Custom case", ""))
  picker.value = currentCase.scenario_id || ""
  picker.onchange = () => runAction(async () => {
    const selected = scenarios.find(sc => sc.id === picker.value)
    try {
      if (selected) await startCase(selected.case)
    } finally {
      picker.value = currentCase.scenario_id || ""
    }
  })
  const sel = byId("adv-scenario")
  const prevVal = sel.value
  sel.replaceChildren(
    ...scenarios.map(sc => {
      const opt = element("option", sc.name)
      opt.value = sc.id
      return opt
    }),
    (() => {
      const opt = element("option", "Current active case (" + currentCase.lot + ")")
      opt.value = "__current__"
      return opt
    })()
  )
  if (prevVal && [...sel.options].some(o => o.value === prevVal)) sel.value = prevVal
}

function render() {
  if (offline) {
    result = fromOfflineSolve(currentCase, evidence)
  }
  const resolved = result.distribution.every(d => d.exposure === "confirmed")
  const activeScenario = scenarios.find(s => s.id === currentCase.scenario_id)
  byId("case-label").textContent = currentCase.factory || (activeScenario ? "Demo case" : "Investigation")
  byId("title").textContent = currentCase.ingredient + " · Lot " + currentCase.lot
  const runSummary = currentCase.consumed_grams
    ? number(currentCase.consumed_grams) + " g consumed across " + currentCase.runs.length + " production runs."
    : (currentCase.affected_count || 1) + " of " + currentCase.runs.length + " production runs used this ingredient lot."
  byId("summary").textContent = runSummary
  byId("entries").textContent = evidence.length
  byId("reset").textContent = currentCase.scenario_id === scenarios[0].id ? "Reset demo" : "Load default demo"
  byId("status").textContent = resolved ? "Scope resolved" : "Under investigation"
  byId("status").classList.toggle("resolved", resolved)
  byId("solver-latency").textContent = result.solver_engine || "OR-Tools CP-SAT"
  byId("packets").textContent = number(result.packets_in_scope)
  byId("spared").textContent = number(result.packets_spared || 0)
  byId("shipments").textContent = number(result.distribution.length)
  byId("histories").textContent = number(result.history_count)

  const lotsByRun = new Map(currentCase.runs.map(r => [r.id, r.lot]))
  byId("rows").replaceChildren(...result.distribution.map(row => {
    const tr = element("tr", undefined, row.exposure === "possible" ? "clickable" : "")
    const origins = row.possible_origins.join(" | ")
    const finishedLots = [...new Set(row.possible_origins.map(rid => lotsByRun.get(rid) || rid))].join(" | ")
    const destText = row.recipient ? `${row.destination} (${row.recipient})` : row.destination
    const cells = [
      row.id,
      origins,
      finishedLots,
      destText,
      number(row.packets),
      row.exposure === "confirmed" ? "Confirmed" : "Possible"
    ]
    cells.forEach((val, idx) => {
      const td = element("td", val)
      if (idx === 5) td.className = row.exposure
      tr.append(td)
    })
    const destination = tr.cells[3]
    destination.replaceChildren(button(destText, "plain destination-link", () => inspectShipment(row, row)))
    return tr
  }))

  const note = byId("scope-note")
  note.replaceChildren()
  const excludedCount = result.cleared_shipments ? result.cleared_shipments.length : 0
  note.append(element("span", result.packets_spared
    ? `${number(result.packets_spared)} packets ruled out across ${excludedCount} shipment${excludedCount === 1 ? "" : "s"}.`
    : "Select a destination to see why it remains in scope."))

  if (result.cleared_shipments && result.cleared_shipments.length) {
    const det = element("details", undefined, "cleared-list")
    det.append(element("summary", `View ${result.cleared_shipments.length} excluded shipments`))
    for (const cs of result.cleared_shipments) {
      det.append(element("div", `${cs.id} · ${cs.destination} — ${number(cs.packets)} packets (0 feasible contamination paths)`))
    }
    note.append(det)
  }

  renderMap()
  renderRanking()
  renderFlowGraph()
  renderPaths()
  renderLog()
}

let mapView = "geo"
let locations
let stopAtlas

function showMapView() {
  const geo = mapView === "geo" && locations
  byId("geo-view").disabled = !locations
  byId("geo-view").title = locations ? "" : "Use Production for destinations without a unique map location."
  byId("geo-view").setAttribute("aria-pressed", Boolean(geo))
  byId("run-view").setAttribute("aria-pressed", !geo)
  byId("atlas").hidden = !geo
  byId("map").hidden = Boolean(geo)
  drawLinks()
}

byId("geo-view").onclick = () => {
  mapView = "geo"
  showMapView()
}
byId("run-view").onclick = () => {
  mapView = "run"
  showMapView()
}

function renderMap() {
  const input = currentCase
  locations = atlasPoints(input.shipments)
  if (locations && new Set(result.distribution.flatMap(s => s.possible_origins)).size > 7) locations = null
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
    const node = button("", "node destination", () => inspectShipment(shipment, row))
    node.classList.toggle("inactive", !row)
    node.classList.toggle("confirmed", row?.exposure === "confirmed")
    const caption = shipment.id + " · " + number(shipment.packets) + " pkts"
    node.append(element("strong", shipment.destination), element("small", caption))
    destinations.append(node)
  }
  showMapView()
}

function drawLinks() {
  stopAtlas?.()
  if (!result || byId("dashboard").hidden) return
  if (!byId("atlas").hidden) {
    stopAtlas = drawAtlas(locations, result, inspectShipment)
    return
  }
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
  const input = currentCase
  const certainRuns = new Set()
  for (const entry of (storedCase?.evidence || [])) {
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
const mapObserver = new ResizeObserver(drawLinks)
mapObserver.observe(byId("map"))
mapObserver.observe(byId("atlas"))
document.fonts.ready.then(drawLinks)


function explainCapacity(shipment) {
  const input = currentCase
  const evidence = storedCase?.evidence || []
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


function inspectShipment(shipment, row) {
  const box = byId("shipment-details")
  byId("shipment-heading").textContent = shipment.destination + " · " + shipment.id
  const status = !row ? "Ruled out" : row.exposure === "confirmed" ? "Confirmed" : "Possible"
  box.replaceChildren(element("p", number(shipment.packets) + " packets · " + status))
  if (!row) {
    box.append(element("p", "No feasible history links this shipment to lot " + currentCase.lot + "."))
  } else {
    const routes = [
      ["With exposure", row.included_witness],
      ["Without exposure", row.excluded_witness]
    ]
    for (const [title, witness] of routes) {
      if (!witness) continue
      const card = element("div", undefined, "witness")
      const origins = Object.keys(witness.affected_runs).join(" + ")
      card.append(element("h3", title), element("p", "Lot " + currentCase.lot + " used in " + origins),
        element("p", shipment.id + " shipped from " + witness.origins[shipment.id]))
      box.append(card)
    }
    if (row.exposure === "confirmed") {
      box.append(element("p", explainCapacity(row) || "Every feasible history includes this shipment."))
    }
  }
  byId("shipment-dialog").showModal()
}

function renderRanking() {
  const container = byId("ranking")
  container.replaceChildren()
  byId("missing").textContent = result.ranking.length + " missing"

  byId("rank-priority").classList.toggle("active", rankMode === "priority")
  byId("rank-scope").classList.toggle("active", rankMode === "worst_packets")

  const adaptive = byId("adaptive-banner")
  const resolved = result.distribution.every(s => s.exposure === "confirmed")
  byId("records-title").firstChild.textContent = resolved ? "Scope confirmed" : "Next record "
  byId("missing").hidden = resolved
  byId("rank-priority").parentElement.hidden = resolved
  if (!resolved && result.two_step_plan && result.ranking.length > 1 && result.two_step_plan.worst_packets < result.ranking[0].worst_packets) {
    const plan = result.two_step_plan
    const branches = plan.branches.map(b => {
      const line = element("div", undefined, "plan-branch")
      const value = (b.values || ["Unreadable"]).join(" + ")
      line.append(element("span", value), element("span", "→"),
        element("b", b.next_record ? recordDisplayName(b.next_record) : "No further guaranteed reduction"))
      return line
    })
    adaptive.hidden = false
    adaptive.replaceChildren(
      element("strong", "Two-record plan"),
      element("div", "Start with " + recordDisplayName(plan.first_record)), ...branches,
      element("div", "At most " + number(plan.worst_packets) + " packets left", "plan-result")
    )
  } else {
    adaptive.hidden = true
  }

  if (resolved || !result.ranking.length) {
    container.append(element("p", resolved ? "All feasible histories agree on the affected shipments." : "No records remain. Keep all possible shipments in scope.", "message"))
    const explanation = result.distribution.map(explainCapacity).find(Boolean)
    if (explanation) container.append(element("p", explanation, "inference"))
    if (resolved) container.append(button("Review recall notice", "primary", () => byId("open-notice").click()))
    return
  }

  const top = result.ranking[0]
  if (top.guaranteed_reduction === 0) {
    container.append(element("p", "No single record guarantees a smaller scope.", "message"))
  }

  const other = element("details", undefined, "alternatives")
  other.append(element("summary", "Other records (" + (result.ranking.length - 1) + ")"))
  result.ranking.forEach((record, index) => {
    const isBest = index === 0 && (record.guaranteed_reduction > 0 || result.two_step_plan)
    const panel = element("div", undefined, isBest ? "record best" : "record")
    const topRow = element("div", undefined, "record-top")
    if (isBest) topRow.append(element("span", "Retrieve first", "eyebrow"))
    else topRow.append(element("span", "Alternative", "record-sub"))
    const effortCls = record.retrieval_time_min <= 8 ? "effort-pill fast" : (record.retrieval_time_min >= 30 ? "effort-pill slow" : "effort-pill")
    topRow.append(element("span", `${record.retrieval_time_min} min retrieval`, effortCls))
    panel.append(topRow)

    panel.append(element("h3", record.label || recordDisplayName(record.record)))
    if (rankMode === "priority") {
      panel.append(element("strong", `${number(record.priority_score)} pkts/min`))
      panel.append(element("p", `−${number(record.guaranteed_reduction)} packets guaranteed · At most ${number(record.worst_packets)} left`, "record-sub"))
    } else {
      panel.append(element("strong", `−${number(record.guaranteed_reduction)} packets`))
      panel.append(element("p", `At most ${number(record.worst_packets)} left · ${number(record.priority_score)} pkts/min`, "record-sub"))
    }

    const details = element("details")
    details.append(element("summary", "View " + record.outcomes.length + " possible outcomes"))
    for (const outcome of record.outcomes) {
      const label = outcome.values ? outcome.values.join(" + ") : "Unreadable / missing"
      details.append(element("div", `${label} → ${number(outcome.packets)} packets left`))
    }
    const scan = button((offline ? "Reveal " : "Scan ") + (record.label || recordDisplayName(record.record)), isBest ? "primary" : "outline", () => openRecord(record))
    scan.classList.add("scan-action")
    panel.append(scan, details)
    if (index === 0) container.append(panel)
    else other.append(panel)
  })
  if (result.ranking.length > 1) container.append(other)
}

function renderFlowGraph() {
  const wrap = byId("flow-graph-wrap")
  wrap.replaceChildren()
  const histories = result.competing_histories || []
  if (!histories.length) return
  if (histories.length === 1) historyView = "both"

  const histA = histories[0]
  const histB = histories[1] || null
  const showA = historyView === "both" || historyView === "a"
  const showB = histB && (historyView === "both" || historyView === "b")

  const legend = element("div", undefined, "flow-legend")
  const itemA = element("span", undefined, "legend-item")
  itemA.append(element("span", undefined, "legend-dot dot-a"), element("span", "History A path"))
  legend.append(itemA)
  if (histB) {
    const itemB = element("span", undefined, "legend-item")
    itemB.append(element("span", undefined, "legend-dot dot-b"), element("span", "History B path"))
    const itemS = element("span", undefined, "legend-item")
    itemS.append(element("span", undefined, "legend-dot dot-shared"), element("span", "Shared by A & B"))
    legend.append(itemB, itemS)
  }
  wrap.append(legend)

  const runs = currentCase.runs
  const ships = currentCase.shipments
  const rowCount = Math.max(runs.length, ships.length, 3)
  const height = Math.max(220, rowCount * 52 + 54)
  const width = 820
  const svg = svgEl("svg", { class: "flow-svg", viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": "Competing histories flow graph" })

  // Column titles
  svg.append(
    svgEl("text", { x: 24, y: 22, fill: "#a1b3c6", "font-size": 11, "font-weight": 700 }, "INGREDIENT BATCH"),
    svgEl("text", { x: 280, y: 22, fill: "#a1b3c6", "font-size": 11, "font-weight": 700 }, "MIXER / PRODUCTION RUN"),
    svgEl("text", { x: 575, y: 22, fill: "#a1b3c6", "font-size": 11, "font-weight": 700 }, "OUTBOUND SHIPMENT & CITY")
  )

  const aRuns = new Set(showA ? Object.keys(histA.affected_runs) : [])
  const bRuns = new Set(showB ? Object.keys(histB.affected_runs) : [])
  const aShip = new Set(showA ? histA.exposed_shipments : [])
  const bShip = new Set(showB ? histB.exposed_shipments : [])

  const batchPos = { x: 185, y: height / 2 + 8 }
  const runPos = new Map()
  runs.forEach((r, idx) => {
    const step = (height - 56) / runs.length
    runPos.set(r.id, { x: 280, y: 42 + step * idx + step / 2 })
  })
  const shipPos = new Map()
  ships.forEach((s, idx) => {
    const step = (height - 56) / ships.length
    shipPos.set(s.id, { x: 575, y: 42 + step * idx + step / 2 })
  })

  function edgeColor(inA, inB) {
    if (inA && inB) return "#7bb0ff"
    if (inA) return "#67efd1"
    if (inB) return "#ffb16f"
    return "#33475a"
  }

  function drawCurve(x1, y1, x2, y2, color, active) {
    const mx = (x1 + x2) / 2
    svg.append(svgEl("path", {
      d: `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`,
      fill: "none",
      stroke: color,
      "stroke-width": active ? 3 : 1.4,
      "stroke-dasharray": active ? undefined : "4 4",
      opacity: active ? 0.92 : 0.65
    }))
  }

  // Batch -> Run edges
  for (const r of runs) {
    const pos = runPos.get(r.id)
    const inA = aRuns.has(r.id)
    const inB = bRuns.has(r.id)
    drawCurve(batchPos.x, batchPos.y, pos.x, pos.y, edgeColor(inA, inB), inA || inB)
  }

  // Run -> Shipment edges
  for (const s of ships) {
    const sp = shipPos.get(s.id)
    const cands = s.candidates || runs.map(r => r.id)
    for (const rid of cands) {
      const rp = runPos.get(rid)
      const inA = showA && histA.origins[s.id] === rid && aRuns.has(rid)
      const inB = showB && histB.origins[s.id] === rid && bRuns.has(rid)
      drawCurve(rp.x + 210, rp.y, sp.x, sp.y, edgeColor(inA, inB), inA || inB)
    }
  }

  // Batch node
  svg.append(
    svgEl("rect", { x: 20, y: batchPos.y - 26, width: 165, height: 52, rx: 10, fill: "#123534" }),
    svgEl("text", { x: 32, y: batchPos.y - 5, fill: "#99ebce", "font-size": 11, "font-weight": 700 }, `LOT ${currentCase.lot}`),
    svgEl("text", { x: 32, y: batchPos.y + 13, fill: "white", "font-size": 12.5, "font-weight": 600 }, currentCase.ingredient.slice(0, 20))
  )

  // Run nodes
  for (const r of runs) {
    const pos = runPos.get(r.id)
    const inA = aRuns.has(r.id)
    const inB = bRuns.has(r.id)
    const active = inA || inB
    const stroke = edgeColor(inA, inB)
    const fill = active ? (inA && inB ? "#182e47" : (inA ? "#163a3d" : "#3b2b22")) : "#152333"
    const label = r.mixer_id ? `${r.id} · ${r.shift} · ${r.mixer_id}` : `${r.id} · ${r.shift}`
    svg.append(
      svgEl("rect", { x: pos.x, y: pos.y - 19, width: 210, height: 38, rx: 8, fill, stroke, "stroke-width": active ? 2 : 1 }),
      svgEl("text", { x: pos.x + 12, y: pos.y - 2, fill: "#f2f6fb", "font-size": 12.5, "font-weight": 700 }, label),
      svgEl("text", { x: pos.x + 12, y: pos.y + 13, fill: "#a1b3c6", "font-size": 11 }, `Finished lot ${r.lot}`)
    )
  }

  // Shipment nodes
  for (const s of ships) {
    const pos = shipPos.get(s.id)
    const inA = aShip.has(s.id)
    const inB = bShip.has(s.id)
    const active = inA || inB
    const stroke = edgeColor(inA, inB)
    const fill = active ? (inA && inB ? "#182e47" : (inA ? "#163a3d" : "#3b2b22")) : "#152333"
    svg.append(
      svgEl("rect", { x: pos.x, y: pos.y - 19, width: 222, height: 38, rx: 8, fill, stroke, "stroke-width": active ? 2 : 1 }),
      svgEl("text", { x: pos.x + 12, y: pos.y - 2, fill: "#f2f6fb", "font-size": 12.5, "font-weight": 700 }, `${s.id} · ${s.destination}`),
      svgEl("text", { x: pos.x + 12, y: pos.y + 13, fill: "#a1b3c6", "font-size": 11 }, `${number(s.packets)} packets${active ? " · IN PATH" : ""}`)
    )
  }

  wrap.append(svg)
}

function renderPaths() {
  const histories = result.competing_histories || []
  const paths = byId("paths")
  paths.replaceChildren()
  const agreement = histories.length > 1 && histories[0].exposed_shipments.join() === histories[1].exposed_shipments.join()
  byId("route-title").textContent = result.history_count === 1 ? "Identified route"
    : agreement ? "Two histories, same exposure" : "Competing histories"
  byId("next").hidden = result.history_count < 3
  byId("view-b").disabled = histories.length < 2
  syncHistoryButtons()

  const runsMap = new Map(currentCase.runs.map(r => [r.id, r]))
  const shipsMap = new Map(currentCase.shipments.map(s => [s.id, s]))

  histories.forEach((history, index) => {
    const isB = index === 1
    if (historyView === "a" && isB) return
    if (historyView === "b" && !isB) return
    const group = element("div", undefined, isB ? "path path-b" : "path")
    const cities = history.exposed_shipments.map(sid => shipsMap.get(sid).destination).join(", ")
    group.append(element("h3", `${history.label || ("History " + (isB ? "B" : "A"))} → ${cities || "No exposed shipments"}`))
    for (const sid of history.exposed_shipments) {
      const s = shipsMap.get(sid)
      const rid = history.origins[sid]
      const r = runsMap.get(rid)
      const route = element("div", undefined, "route")
      const stops = [
        currentCase.lot,
        r.mixer_id ? `${r.id} (${r.mixer_id} · ${r.shift})` : `${r.id} · ${r.shift}`,
        r.lot,
        `${s.id} · ${s.destination} (${number(s.packets)})`
      ]
      for (const stop of stops) route.append(element("span", stop))
      group.append(route)
    }
    if (agreement) {
      const remaining = currentCase.shipments.filter(s => !history.exposed_shipments.includes(s.id))
      group.append(element("p", remaining.map(s => s.id + " from " + history.origins[s.id]).join(" · ")))
    }
    paths.append(group)
  })
}

function renderLog() {
  const log = byId("timeline")
  log.replaceChildren()
  if (!evidence.length) {
    log.append(element("p", "No records entered yet. Reveal a record or upload scanned paperwork from the Investigation tab.", "message"))
    return
  }
  evidence.forEach((entry, index) => {
    const row = element("div", undefined, "log-row")
    const valText = entry.values ? entry.values.join(" + ") : "Marked illegible / missing (all histories preserved)"
    row.append(element("h3", recordDisplayName(entry.type)), element("span", valText))
    const source = storedCase?.events.find(e => e.entry?.record === entry.type && e.entry?.revision === storedCase.evidence[index].revision)?.source
    if (source) {
      const details = element("details")
      details.append(element("summary", source.engine + " · Reviewed"),
        element("p", source.fields.join(" · ")), element("small", "SHA-256 " + source.sha256))
      row.append(details)
    }
    if (index === evidence.length - 1) {
      row.append(button("Undo entry", "outline", () => runAction(async () => {
        if (offline) {
          evidence.pop()
          render()
        } else {
          const updated = await requestJson(`/api/cases/${storedCase.id}/undo?rank_by=${rankMode}`, { revision: storedCase.revision })
          acceptCase(updated)
        }
      })))
    }
    log.append(row)
  })
}

function openRecord(item) {
  const record = item.record
  activeRecord = record
  if (offline) return openManual(item)
  draft = null
  byId("scan-title").textContent = recordDisplayName(record)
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
  if (currentCase.scenario_id === "scan-s17" && ["mixer", "shift", "D1", "D3"].includes(file)) {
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
    const blob = typeof input === "string" ? await requestJson(input, null, true) : input
    if (picture) URL.revokeObjectURL(picture)
    picture = URL.createObjectURL(blob)
    byId("photo-img").src = picture
    const form = new FormData()
    form.append("record", activeRecord)
    form.append("revision", storedCase.revision)
    form.append("image", blob, "record.jpg")
    const data = await requestJson("/api/cases/" + storedCase.id + "/scan", form)
    const photo = byId("photo")
    photo.querySelectorAll(".box").forEach(node => node.remove())
    const reading = byId("reading")
    reading.replaceChildren(element("div", "AI extraction · RapidOCR", "eyebrow"))
    for (const line of data.lines.filter(l => l.matched)) {
      const box = element("div", undefined, "box")
      const [left, top, width, height] = line.box.map(value => value * 100 + "%")
      Object.assign(box.style, { left, top, width, height })
      photo.append(box)
      reading.append(element("strong", line.text), element("small", Math.round(line.score * 100) + "% recognition confidence"))
    }
    reading.append(element("p", "Verify both fields against the sheet before applying."))
    byId("scan-view").hidden = false
    byId("upload-options").hidden = true
    byId("scan-status").textContent = impact(data.preview)
    draft = { record: activeRecord, values: data.values, revision: storedCase.revision, receipt: data.receipt }
    byId("approve").hidden = false
  }, "scan-error").finally(() => {
    if (!draft) byId("scan-status").textContent = ""
  })
}

function impact(preview) {
  const removed = result.packets_in_scope - preview.packets_in_scope
  const destinations = preview.distribution.map(s => s.destination).join(", ")
  return number(removed) + " packets would leave scope. " + number(preview.packets_in_scope) +
    " would remain" + (destinations ? " in " + destinations : "") + "."
}


byId("image").onchange = event => {
  if (event.target.files[0]) scanImage(event.target.files[0])
}
byId("manual").onclick = () => {
  byId("scan-dialog").close()
  openManual({record: activeRecord})
}
byId("approve").onclick = () => runAction(async () => {
  const data = await requestJson("/api/cases/" + storedCase.id + "/evidence?rank_by=" + rankMode, draft)
  acceptCase(data)
  byId("scan-dialog").close()
}, "scan-error")

function openManual(record) {
  activeRecord = record.record
  byId("record-title").textContent = record.label || recordDisplayName(activeRecord)
  const isDispatch = activeRecord.startsWith("dispatch:")
  if (isDispatch) {
    const sid = activeRecord.slice(9)
    const ship = currentCase.shipments.find(s => s.id === sid)
    byId("instructions").textContent = `Select the production run that supplied shipment ${sid} (${ship ? ship.destination : ""}).`
    const candidates = (ship && ship.candidates) || currentCase.runs.map(r => r.id)
    byId("options").replaceChildren(...candidates.map(cid => {
      const r = currentCase.runs.find(x => x.id === cid)
      const label = element("label")
      const input = element("input")
      input.type = "radio"
      input.name = "dispatch-choice"
      input.value = cid
      label.append(input, r ? `${r.id} · ${r.shift} · Lot ${r.lot}` : cid)
      return label
    }))
  } else if (activeRecord === "mixer") {
    byId("instructions").textContent = `Select every run listed for ${currentCase.lot} in the mixer log.`
    byId("options").replaceChildren(...currentCase.runs.map(run => {
      const label = element("label")
      const input = element("input")
      input.type = "checkbox"
      input.value = run.id
      label.append(input, `${run.id} · ${run.shift}${run.mixer_id ? " · " + run.mixer_id : ""} (Lot ${run.lot})`)
      return label
    }))
  } else {
    byId("instructions").textContent = `Select every shift listed for ${currentCase.lot} in the shift register.`
    const shifts = [...new Set(currentCase.runs.map(r => r.shift))]
    byId("options").replaceChildren(...shifts.map(sh => {
      const label = element("label")
      const input = element("input")
      input.type = "checkbox"
      input.value = sh
      label.append(input, sh)
      return label
    }))
  }
  byId("mark-unreadable").checked = false
  byId("options").style.opacity = "1"
  byId("error").textContent = ""
  byId("preview-result").textContent = ""
  byId("preview").hidden = offline
  byId("record-dialog").showModal()
}

function selectedValues() {
  if (byId("mark-unreadable").checked) return null
  return Array.from(document.querySelectorAll("#options input:checked"), input => input.value)
}

byId("mark-unreadable").onchange = () => {
  const unreadable = byId("mark-unreadable").checked
  for (const inp of document.querySelectorAll("#options input")) inp.disabled = unreadable
  byId("options").style.opacity = unreadable ? "0.45" : "1"
  byId("preview-result").textContent = ""
  byId("error").textContent = ""
}

byId("options").onchange = () => {
  byId("preview-result").textContent = ""
  byId("error").textContent = ""
}

byId("preview").onclick = () => runAction(async () => {
  const values = selectedValues()
  if (values !== null && !values.length) throw new Error("Select at least one value, or mark the document illegible.")
  const data = await requestJson(`/api/cases/${storedCase.id}/preview?rank_by=${rankMode}`, {
    revision: storedCase.revision, record: activeRecord, values
  })
  const reduction = result.packets_in_scope - data.result.packets_in_scope
  byId("preview-result").textContent = `${number(data.result.packets_in_scope)} packets would remain in scope. ${number(reduction)} would be ruled out.`
}, "error")

byId("record-form").onsubmit = event => {
  event.preventDefault()
  const values = selectedValues()
  runAction(async () => {
    if (values !== null && !values.length) throw new Error("Select at least one value, or mark the document illegible.")
    if (offline) {
      const entry = { type: activeRecord, values }
      if (values !== null) solve(offlineConvertCase(currentCase).runs, currentCase.affected_count || 1, [...evidence, entry])
      evidence.push(entry)
      render()
    } else {
      const updated = await requestJson(`/api/cases/${storedCase.id}/evidence?rank_by=${rankMode}`, {
        revision: storedCase.revision, record: activeRecord, values
      })
      acceptCase(updated)
    }
    byId("record-dialog").close()
  }, "error")
}

function parseCsvRows(text) {
  const lines = text.trim().split(/\r?\n/).filter(l => l.trim())
  if (!lines.length) throw new Error("Empty CSV file.")
  const firstCols = lines[0].split(",").map(s => s.trim().toLowerCase())
  const hasHeader = firstCols[0] === "run_id" || firstCols[0] === "run"
  const dataLines = hasHeader ? lines.slice(1) : lines
  const runsMap = new Map()
  const shipments = []
  dataLines.forEach((line, idx) => {
    const cols = line.split(",").map(s => s.trim())
    if (cols.length < 5) throw new Error(`Row ${idx + 1}: expected at least 5 columns (run_id, shift, finished_lot, destination_city, packets).`)
    const [runId, shift, lot, destination, pktStr, candidatesCol, shipIdCol, recipient, address, phone] = cols
    const packets = Number(pktStr)
    if (!runId || !shift || !lot || !destination || !Number.isInteger(packets) || packets < 1) {
      throw new Error(`Row ${idx + 1}: invalid run or packet count.`)
    }
    if (!runsMap.has(runId)) runsMap.set(runId, { id: runId, shift, lot })
    const candidates = candidatesCol ? candidatesCol.split(/[|;]/).map(s => s.trim()).filter(Boolean) : [runId]
    for (const c of candidates) {
      if (!runsMap.has(c) && c === runId) runsMap.set(c, { id: c, shift, lot })
    }
    shipments.push({
      id: shipIdCol || `D${idx + 1}`,
      destination,
      packets,
      candidates,
      ...(recipient ? { recipient } : {}),
      ...(address ? { address } : {}),
      ...(phone ? { phone } : {})
    })
  })
  return {
    ingredient: byId("case-form").ingredient.value.trim() || "Ingredient",
    lot: byId("case-form").lot.value.trim() || "LOT-01",
    affected_count: Number(byId("case-form").count.value) || 1,
    runs: [...runsMap.values()],
    shipments
  }
}

byId("case-file-input").onchange = async event => {
  const file = event.target.files[0]
  if (!file) return
  runAction(async () => {
    const text = await file.text()
    let caseObj
    if (file.name.toLowerCase().endsWith(".json")) {
      const parsed = JSON.parse(text)
      caseObj = parsed.case || parsed
    } else {
      caseObj = parseCsvRows(text)
    }
    await startCase(caseObj)
    byId("case-dialog").close()
    event.target.value = ""
  }, "case-error")
}

function parseManualCaseForm(form) {
  const data = new FormData(form)
  const ingredient = data.get("ingredient").trim()
  const lot = data.get("lot").trim()
  const count = Number(data.get("count"))
  if (!ingredient || !lot) throw new Error("Enter the ingredient and lot ID.")
  const runs = new Map()
  const shipments = []
  let idx = 0
  for (const [i, line] of data.get("data").trim().split(/\r?\n/).entries()) {
    if (!line.trim()) continue
    idx += 1
    const fields = line.split(",").map(v => v.trim())
    const [id, shift, finished, city, quantity] = fields
    const packets = Number(quantity)
    if (fields.length !== 5 || fields.some(v => !v) || !/^\d+$/.test(quantity) || packets < 1) {
      throw new Error(`Check line ${i + 1}. Use five fields: Run, Shift, Finished lot, Destination, Packets.`)
    }
    if (!runs.has(id)) runs.set(id, { id, shift, lot: finished })
    const run = runs.get(id)
    if (run.shift !== shift || run.lot !== finished) throw new Error(`Check shift and finished lot consistency for ${id}.`)
    shipments.push({ id: `D${idx}`, destination: city, packets, candidates: [id] })
  }
  return { ingredient, lot, affected_count: count, runs: [...runs.values()], shipments }
}

async function startCase(caseDef) {
  if (offline) {
    if (caseDef.shipments.some(s => s.candidates?.length !== 1) || !caseDef.affected_count) {
      throw new Error("Use the local server for cases with uncertain origins or quantities.")
    }
    currentCase = caseDef
    evidence = []
    comparison = 0
    renderScenarioBar()
    render()
    switchTab("investigation")
    return
  }
  const created = await requestJson(`/api/cases?rank_by=${rankMode}`, caseDef)
  comparison = 0
  historyView = "both"
  acceptCase(created)
  switchTab("investigation")
}

byId("case-form").onsubmit = event => {
  event.preventDefault()
  runAction(async () => {
    await startCase(parseManualCaseForm(event.target))
    byId("case-dialog").close()
  }, "case-error")
}

// Messy Paperwork Capture
function openPaperworkModal() {
  extractedPaperwork = null
  byId("paperwork-file").value = ""
  byId("paperwork-text").value = ""
  byId("paperwork-preview-wrap").hidden = true
  byId("paperwork-img-preview").hidden = true
  byId("paperwork-error").textContent = ""
  byId("paperwork-commit-btn").disabled = true
  byId("paperwork-dialog").showModal()
}

function renderExtractedPaperwork(data) {
  extractedPaperwork = data
  byId("paperwork-preview-wrap").hidden = false
  const card = byId("paperwork-extracted")
  card.replaceChildren(
    element("div", `Detected Document: ${recordDisplayName(data.record_type)} · Confidence: ${data.confidence.toUpperCase()}`),
    element("div", `Lot / Batch Detected: ${data.detected_lot || "Not detected"} ${data.lot_matches_case === true ? "(Matches active lot)" : ""}`),
    element("div", `Quantity Found: ${data.detected_quantity || "Not stated"}`),
    element("div", data.raw_excerpt ? `Excerpt: "${data.raw_excerpt}"` : "No readable text detected — select confirmed values below.")
  )

  const optsWrap = byId("paperwork-verify-options")
  optsWrap.replaceChildren(element("strong", "Human Verification Gate — Confirm exact values before updating CP-SAT:"))
  const suggested = new Set(data.suggested_values || [])
  const choices = data.record_type === "shift"
    ? [...new Set(currentCase.runs.map(r => r.shift))]
    : currentCase.runs.map(r => r.id)
  for (const val of choices) {
    const lbl = element("label")
    const inp = element("input")
    inp.type = data.record_type.startsWith("dispatch:") ? "radio" : "checkbox"
    inp.name = "pw-val"
    inp.value = val
    inp.checked = suggested.has(val)
    lbl.append(inp, val)
    optsWrap.append(lbl)
  }
  byId("paperwork-commit-btn").disabled = data.lot_matches_case === false
  if (data.lot_matches_case === false) byId("paperwork-error").textContent = "The record references a different lot."
}

async function runPaperworkExtract(sampleKind = null) {
  if (offline) throw new Error("Run python server.py to enable PDF/photo extraction.")
  const file = byId("paperwork-file").files[0]
  const textVal = byId("paperwork-text").value.trim()
  if (file && file.type.startsWith("image/")) {
    const img = byId("paperwork-img-preview")
    img.src = URL.createObjectURL(file)
    img.hidden = false
  } else {
    byId("paperwork-img-preview").hidden = true
  }

  let data
  if (sampleKind) {
    data = await requestJson("/api/paperwork/extract", { case: currentCase, sample: sampleKind })
  } else if (file) {
    const fd = new FormData()
    fd.append("case", JSON.stringify(currentCase))
    fd.append("file", file)
    if (textVal) fd.append("text_override", textVal)
    data = await requestJson("/api/paperwork/extract", fd)
  } else if (textVal) {
    data = await requestJson("/api/paperwork/extract", { case: currentCase, filename: "pasted-log.txt", text: textVal })
  } else {
    throw new Error("Select a file, paste text, or choose a sample scan.")
  }
  renderExtractedPaperwork(data)
}

byId("open-paperwork").onclick = openPaperworkModal
byId("sample-mixer-pdf").onclick = () => runAction(() => runPaperworkExtract("mixer_pdf"), "paperwork-error")
byId("sample-shift-scan").onclick = () => runAction(() => runPaperworkExtract("shift_scan"), "paperwork-error")
byId("paperwork-extract-btn").onclick = () => runAction(() => runPaperworkExtract(null), "paperwork-error")

byId("paperwork-form").onsubmit = event => {
  event.preventDefault()
  runAction(async () => {
    if (extractedPaperwork?.lot_matches_case === false) throw new Error("The document references another lot.")
    if (!extractedPaperwork) throw new Error("Extract fields first.")
    const chosen = Array.from(document.querySelectorAll("#paperwork-verify-options input:checked"), i => i.value)
    if (!chosen.length) throw new Error("Verify at least one value before applying.")
    const updated = await requestJson(`/api/cases/${storedCase.id}/evidence?rank_by=${rankMode}`, {
      revision: storedCase.revision,
      record: extractedPaperwork.record_type,
      values: chosen
    })
    acceptCase(updated)
    byId("paperwork-dialog").close()
  }, "paperwork-error")
}

// Targeted Recall Notice
byId("open-notice").onclick = () => runAction(async () => {
  if (offline) {
    const lines = result.distribution.map(r => `[${r.exposure.toUpperCase()}] ${r.id} -> ${r.destination} (${number(r.packets)} packets)`)
    latestNotice = {
      notice_ref: `RL-${currentCase.lot}-LOCAL`,
      packets_in_scope: result.packets_in_scope,
      packets_spared: result.packets_spared || 0,
      affected_cities: [...new Set(result.distribution.map(r => r.destination))],
      missing_contact_shipments: [],
      notice_text: `RECALL NOTICE: ${currentCase.ingredient} · Lot ${currentCase.lot}\n\n` + lines.join("\n")
    }
  } else {
    latestNotice = await requestJson(`/api/cases/${storedCase.id}/notice`)
  }
  const summary = byId("notice-summary")
  summary.replaceChildren(
    element("span", `Ref: ${latestNotice.notice_ref}`, "notice-pill"),
    element("span", `Recall Scope: ${number(latestNotice.packets_in_scope)} packets`, "notice-pill"),
    element("span", `Safe Stock Spared: ${number(latestNotice.packets_spared)} packets`, "notice-pill"),
    element("span", `Cities: ${latestNotice.affected_cities.join(", ")}`, "notice-pill")
  )
  byId("notice-text").textContent = latestNotice.notice_text
  byId("notice-dialog").showModal()
})

byId("notice-copy").onclick = () => {
  if (latestNotice) navigator.clipboard?.writeText(latestNotice.notice_text)
}
byId("notice-download").onclick = () => {
  if (!latestNotice) return
  downloadFile(new Blob([latestNotice.notice_text], { type: "text/plain;charset=utf-8" }), `${latestNotice.notice_ref}.txt`)
}
byId("notice-print").onclick = () => window.print()

// Judge Adversarial Mode
function renderAdversarial() {
  const body = byId("adv-body")
  body.replaceChildren()
  if (!advState) return
  const { caseObj, ev, res, adversarial, steps, chronoSteps, truthRevealed } = advState
  const truthExposed = new Set(adversarial.ground_truth.exposed_shipments)
  const currentIds = new Set(res.distribution.map(d => d.id))
  const fnCount = [...truthExposed].filter(id => !currentIds.has(id)).length

  const kpis = element("div", undefined, "adv-grid")
  const c1 = element("div", undefined, fnCount === 0 ? "kpi-card safe" : "kpi-card")
  c1.append(element("div", "Missed shipments", "kpi-label"), element("div", String(fnCount), "kpi-val"))
  const c2 = element("div", undefined, "kpi-card")
  c2.append(element("div", "Current Recall Scope", "kpi-label"), element("div", `${number(res.packets_in_scope)} packets`, "kpi-val"))
  const c3 = element("div", undefined, "kpi-card")
  c3.append(element("div", "Records Checked", "kpi-label"), element("div", `${steps.length} (${number(steps.reduce((s, x) => s + x.time, 0))} min)`, "kpi-val"))
  const c4 = element("div", undefined, "kpi-card")
  c4.append(element("div", "Hidden Records Left", "kpi-label"), element("div", String(res.ranking.length), "kpi-val"))
  kpis.append(c1, c2, c3, c4)
  body.append(kpis)

  const controls = element("div", undefined, "adv-controls")
  const topRec = res.ranking[0]
  const canStep = res.packets_in_scope > adversarial.ground_truth.target_packets && topRec
  const stepBtn = button(
    canStep ? `Auto-Reveal Top Ranked: ${recordDisplayName(topRec.record)} (${topRec.retrieval_time_min} min)` : "Scope Minimized to Ground Truth",
    "primary",
    () => runAction(async () => {
      if (!canStep) return
      const rec = topRec.record
      const ans = adversarial.masked_answers[rec]
      const resp = await requestJson("/api/reveal", {
        case: caseObj, evidence: ev, record: rec, values: ans, rank_by: rankMode
      })
      advState.ev = resp.evidence
      advState.res = resp.result
      advState.steps.push({
        record: rec,
        label: recordDisplayName(rec),
        values: ans,
        time: topRec.retrieval_time_min,
        scopeAfter: resp.result.packets_in_scope,
        solveMs: resp.solve_time_ms
      })
      renderAdversarial()
    })
  )
  stepBtn.disabled = !canStep
  const toggleBtn = button(truthRevealed ? "Mask Ground Truth" : "Reveal Ground Truth", "outline", () => {
    advState.truthRevealed = !advState.truthRevealed
    renderAdversarial()
  })
  controls.append(stepBtn, toggleBtn)
  body.append(controls)

  const secretBox = element("div", undefined, "sealed-box")
  secretBox.append(element("strong", "Sealed Ground Truth (Unknown to Solver): "))
  const secretSpan = element(
    "span",
    `Affected Runs = [${adversarial.ground_truth.affected_runs.join(", ")}] · Truly Exposed Shipments = [${adversarial.ground_truth.exposed_shipments.join(", ")}] (${number(adversarial.ground_truth.target_packets)} packets)`,
    truthRevealed ? "blurred-secret revealed" : "blurred-secret"
  )
  secretBox.append(secretSpan)
  body.append(secretBox)

  if (steps.length) {
    const table = element("table")
    table.style.marginTop = "14px"
    const thead = element("thead")
    const hrow = element("tr")
    for (const col of ["Step", "Record Pulled", "Revealed Answer", "Time (min)", "Remaining Scope", "CP-SAT (ms)"]) {
      hrow.append(element("th", col))
    }
    thead.append(hrow)
    const tbody = element("tbody")
    steps.forEach((st, i) => {
      const tr = element("tr")
      const ansText = st.values ? st.values.join(" + ") : "Unreadable"
      const cols = [String(i + 1), st.label, ansText, String(st.time), number(st.scopeAfter), `${st.solveMs} ms`]
      cols.forEach(v => {
        tr.append(element("td", v))
      })
      tbody.append(tr)
    })
    table.append(thead, tbody)
    body.append(table)
  }
}

byId("adv-start").onclick = () => runAction(async () => {
  if (offline) throw new Error("Run python server.py to run Judge Adversarial Mode.")
  const sel = byId("adv-scenario").value
  const selected = scenarios.find(sc => sc.id === sel)
  const payload = { case: selected?.case || currentCase }
  const data = await requestJson("/api/adversarial/start", payload)
  advState = {
    caseObj: data.case,
    ev: [],
    res: data.result,
    adversarial: data.adversarial,
    steps: [],
    truthRevealed: false
  }
  renderAdversarial()
})

// 50-Trial Benchmark
function renderBenchmark(data) {
  const body = byId("bench-body")
  body.replaceChildren()

  const kpis = element("div", undefined, "adv-grid")
  const cards = [
    ["Missed shipments in simulation", `${data.false_negatives} across ${data.trials} trials`, data.false_negatives === 0],
    ["Records Saved vs Chronological", `${data.record_reduction_vs_chronological_pct}% fewer`, false],
    ["Time Saved vs Chronological", `${data.time_saved_vs_chronological_pct}% faster`, false],
    ["CP-SAT Recalculation Speed", `${data.avg_solve_ms} ms avg (${data.max_solve_ms} ms max)`, true]
  ]
  for (const [label, val, safe] of cards) {
    const c = element("div", undefined, safe ? "kpi-card safe" : "kpi-card")
    c.append(element("div", label, "kpi-label"), element("div", val, "kpi-val"))
    kpis.append(c)
  }
  body.append(kpis)

  // SVG bar chart comparing RecallLens vs Chronological vs Random
  const chartWrap = element("div", undefined, "bench-chart")
  chartWrap.append(element("h3", "Average records checked and retrieval minutes (" + data.trials + " trials)"))
  const svg = svgEl("svg", { viewBox: "0 0 760 190", class: "flow-svg" })
  const maxRec = Math.max(data.avg_records_chronological, data.avg_records_random, 1)
  const bars = [
    ["RecallLens (Minimax CP-SAT)", data.avg_records_recalllens, data.avg_time_recalllens_min, "#67efd1", 38],
    ["Random Document Lookup", data.avg_records_random, data.avg_time_random_min, "#ffb16f", 90],
    ["Chronological Baseline", data.avg_records_chronological, data.avg_time_chronological_min, "#7b97ad", 142]
  ]
  for (const [name, recVal, minVal, color, y] of bars) {
    const w = Math.max(12, Math.round((recVal / maxRec) * 320))
    svg.append(
      svgEl("text", { x: 10, y: y + 14, fill: "#f2f6fb", "font-size": 12.5, "font-weight": 600 }, name),
      svgEl("rect", { x: 245, y: y - 2, width: w, height: 22, rx: 5, fill: color }),
      svgEl("text", { x: 255 + w, y: y + 13, fill: "#f2f6fb", "font-size": 12, "font-weight": 700 }, `${recVal} records · ${minVal} min`)
    )
  }
  chartWrap.append(svg)
  body.append(chartWrap)

  // Sample trials table
  const scroll = element("div", undefined, "scroll")
  const table = element("table")
  const thead = element("thead")
  const hrow = element("tr")
  for (const col of ["Trial", "Runs", "RecallLens Records", "Chronological Records", "RecallLens Time", "Chrono Time", "False Negatives"]) {
    hrow.append(element("th", col))
  }
  thead.append(hrow)
  const tbody = element("tbody")
  for (const row of data.sample_trials) {
    const tr = element("tr")
    for (const val of [
      `#${row.trial}`, `${row.runs} runs`, String(row.recalllens_records),
      String(row.chronological_records), `${row.recalllens_min} min`, `${row.chronological_min} min`, String(row.false_negatives)
    ]) {
      tr.append(element("td", val))
    }
    tbody.append(tr)
  }
  table.append(thead, tbody)
  scroll.append(table)
  body.append(scroll)
}

byId("bench-run").onclick = () => runAction(async () => {
  if (offline) throw new Error("Run python server.py to execute the 50-trial OR-Tools CP-SAT benchmark.")
  const trials = Number(byId("bench-trials").value) || 50
  const seed = Number(byId("bench-seed").value) || 42
  const control = byId("bench-run")
  control.disabled = true
  control.textContent = "Running simulations…"
  try {
    const data = await requestJson("/api/benchmark", { trials, seed })
    renderBenchmark(data)
  } finally {
    control.disabled = false
    control.textContent = "Run benchmark"
  }
})

function downloadFile(blob, filename) {
  const link = element("a")
  link.href = URL.createObjectURL(blob)
  link.download = filename
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}

byId("export").onclick = () => runAction(async () => {
  if (!offline && storedCase) {
    downloadFile(await requestJson(`/api/cases/${storedCase.id}/distribution.csv`, null, true), "recall-lens-distribution.csv")
    return
  }
  const rows = [["Ingredient", "Ingredient lot", "Shipment", "Source runs", "Destination", "Packets", "Exposure"]]
  for (const row of result.distribution) {
    rows.push([currentCase.ingredient, currentCase.lot, row.id, row.possible_origins.join(" | "), row.destination, row.packets, row.exposure])
  }
  const csv = rows.map(r => r.map(v => '"' + String(v).replaceAll('"', '""') + '"').join(",")).join("\r\n")
  downloadFile(new Blob(["\ufeff", csv], { type: "text/csv;charset=utf-8" }), "recall-lens-distribution.csv")
})

// Navigation & Toggles
byId("investigation").onclick = () => switchTab("investigation")
byId("evidence").onclick = () => switchTab("evidence")
byId("adversarial-tab").onclick = () => switchTab("adversarial")
byId("benchmark-tab").onclick = () => switchTab("benchmark")

byId("rank-priority").onclick = () => runAction(async () => {
  rankMode = "priority"
  if (!offline && storedCase) {
    acceptCase(await requestJson(`/api/cases/${storedCase.id}?offset=${comparison}&rank_by=${rankMode}`))
  } else render()
})
byId("rank-scope").onclick = () => runAction(async () => {
  rankMode = "worst_packets"
  if (!offline && storedCase) {
    acceptCase(await requestJson(`/api/cases/${storedCase.id}?offset=${comparison}&rank_by=${rankMode}`))
  } else render()
})

byId("view-both").onclick = () => { historyView = "both"; syncHistoryButtons(); renderFlowGraph(); renderPaths() }
byId("view-a").onclick = () => { historyView = "a"; syncHistoryButtons(); renderFlowGraph(); renderPaths() }
byId("view-b").onclick = () => { historyView = "b"; syncHistoryButtons(); renderFlowGraph(); renderPaths() }
function syncHistoryButtons() {
  byId("view-both").classList.toggle("active", historyView === "both")
  byId("view-a").classList.toggle("active", historyView === "a")
  byId("view-b").classList.toggle("active", historyView === "b")
}

byId("next").onclick = () => runAction(async () => {
  comparison = (comparison + 1) % result.history_count
  if (!offline && storedCase) {
    acceptCase(await requestJson(`/api/cases/${storedCase.id}?offset=${comparison}&rank_by=${rankMode}`))
  } else {
    render()
  }
})

byId("new").onclick = () => {
  byId("case-error").textContent = ""
  byId("case-dialog").showModal()
}
byId("library").hidden = offline
byId("library").onclick = () => runAction(async () => {
  const data = await requestJson("/api/cases")
  const box = byId("saved-cases")
  box.replaceChildren()
  for (const item of data.cases) {
    const label = item.ingredient + " · " + item.lot + " · " + new Date(item.created_at).toLocaleString("en-IN")
    box.append(button(label, "outline", () => runAction(async () => {
      acceptCase(await requestJson("/api/cases/" + item.id))
      byId("case-library").close()
      switchTab("investigation")
    }, "library-error")))
  }
  byId("case-library").showModal()
})

byId("reset").onclick = () => runAction(() => startCase(scenarios[0].case))
for (const cancel of document.querySelectorAll(".cancel")) cancel.onclick = () => cancel.closest("dialog").close()

if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
  const reveal = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue
      entry.target.animate([{ opacity: .55, transform: "translateY(16px)" },
        { opacity: 1, transform: "translateY(0)" }], { duration: 480, easing: "ease-out" })
      reveal.unobserve(entry.target)
    }
  })
  for (const id of ["distribution", "histories-panel"]) reveal.observe(byId(id))
}

function clearSession() {
  sessionStorage.removeItem("recallToken")
  sessionStorage.removeItem("recallCase")
}

byId("sign-out").onclick = () => {
  clearSession()
  location.reload()
}

byId("login-form").onsubmit = event => {
  event.preventDefault()
  runAction(async () => {
    const credentials = Object.fromEntries(new FormData(event.target))
    const response = await fetch(auth.url + "/auth/v1/token?grant_type=password", {
      method: "POST",
      redirect: "error",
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
  if (offline) {
    renderScenarioBar()
    return startCase(scenarios[0].case)
  }
  const [cfg, scData] = await Promise.all([
    requestJson("/api/config"),
    requestJson("/api/scenarios")
  ])
  const scanCase = await requestJson("/examples/ambiguous-dispatch.json")
  scanCase.scenario_id = "scan-s17"
  scenarios = [{
    id: "scan-s17", name: "AI scan · S17", subtitle: "Two missing records",
    description: "One kilogram of spice mix. Four shipments. Eight possible histories.",
    case: scanCase
  }, ...scData.scenarios]
  auth = cfg.supabase
  if (auth) {
    accessToken = sessionStorage.getItem("recallToken")
    if (!accessToken) {
      byId("sign-in").addEventListener("cancel", event => event.preventDefault())
      byId("sign-in").showModal()
      return
    }
    byId("sign-out").hidden = false
  }
  renderScenarioBar()
  const saved = JSON.parse(sessionStorage.getItem("recallCase") || "null")
  if (!saved) return startCase(scenarios[0].case)
  try {
    const data = await requestJson(`/api/cases/${saved.id}?rank_by=${rankMode}`)
    acceptCase(data)
  } catch (error) {
    if (error.message !== "Unknown investigation") throw error
    return startCase(scenarios[0].case)
  }
})
