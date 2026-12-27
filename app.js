const byId = id => document.getElementById(id)
const number = value => value.toLocaleString("en-IN")
const names = { mixer: "Mixer log", shift: "Shift log" }
const demo = {
  ingredient: "Spice mix", lot: "S17", count: 1,
  runs: ["Kochi", "Chennai", "Bengaluru", "Hyderabad"].map((city, i) => ({
    id: "R" + (i + 1), shift: i < 2 ? "Morning" : "Afternoon",
    lot: "F" + (101 + i), packets: 2500, dispatches: [{ city, packets: 2500 }]
  }))
}
let current = demo
let evidence = []
let result
let comparison = 0
let activeRecord

function element(tag, text, className) {
  const node = document.createElement(tag)
  if (text !== undefined) node.textContent = text
  if (className) node.className = className
  return node
}

function button(label, className, action) {
  const node = element("button", label, className)
  node.onclick = action
  return node
}

function showLog(open) {
  byId("dashboard").hidden = open
  byId("log").hidden = !open
  byId("investigation").setAttribute("aria-pressed", !open)
  byId("evidence").setAttribute("aria-pressed", open)
}

function distribution() {
  return result.scope.flatMap(run => run.dispatches.map(dispatch => [
    run.id, run.lot, dispatch.city, dispatch.packets,
    result.appearances.get(run) === result.histories.length ? "Confirmed" : "Possible"
  ]))
}

function render() {
  result = solve(current.runs, current.count, evidence)
  comparison = 0
  const rows = distribution()
  const resolved = result.histories.length === 1
  byId("case-label").textContent = current === demo ? "Demo case   /   Openverse" : "Custom case"
  byId("title").textContent = current.ingredient + " · Lot " + current.lot
  byId("summary").textContent = current.count + " of " + current.runs.length + " production runs used this ingredient lot."
  byId("entries").textContent = evidence.length
  byId("reset").textContent = current === demo ? "Reset demo" : "Load demo"
  byId("status").textContent = resolved ? "Route identified" : "Under investigation"
  byId("status").classList.toggle("resolved", resolved)
  byId("packets").textContent = number(result.total)
  byId("shipments").textContent = number(rows.length)
  byId("histories").textContent = number(result.histories.length)
  byId("rows").replaceChildren(...rows.map(row => {
    const tr = element("tr")
    row.forEach((value, index) => {
      const cell = element("td", index === 3 ? number(value) : value)
      if (index === 4) cell.className = value.toLowerCase()
      tr.append(cell)
    })
    return tr
  }))
  const excluded = current.runs.reduce((sum, run) => sum + run.packets, 0) - result.total
  byId("scope-note").textContent = excluded
    ? number(excluded) + " packets ruled out by the recorded evidence."
    : "All shipments that could contain this lot are included."
  renderRanking()
  renderPaths()
  renderLog()
}

function renderRanking() {
  const container = byId("ranking")
  container.replaceChildren()
  byId("missing").textContent = result.ranking.length
  if (result.histories.length === 1) {
    container.append(element("p", "The evidence identifies the affected runs. Review the distribution list before sharing it.", "message"))
    return
  }
  const best = result.ranking[0].reduction
  if (!best) container.append(element("p", "Neither record guarantees a smaller scope.", "message"))
  for (const record of result.ranking) {
    const recommended = best > 0 && record.reduction === best
    const panel = element("div", undefined, recommended ? "record best" : "record")
    if (recommended) panel.append(element("div", "Retrieve first", "eyebrow"))
    panel.append(element("h3", names[record.type]))
    panel.append(element("strong", "−" + number(record.reduction) + " packets"))
    panel.append(element("p", "Guaranteed reduction · At most " + number(record.worst) + " left"))
    const details = element("details")
    details.append(element("summary", "View " + record.outcomes.length + " possible outcomes"))
    for (const outcome of record.outcomes) {
      details.append(element("div", outcome.values.join(" + ") + " → " + number(outcome.packets) + " packets"))
    }
    panel.append(details, button("Enter " + names[record.type].toLowerCase(), recommended ? "primary" : "outline", () => openRecord(record)))
    container.append(panel)
  }
}

function renderPaths() {
  const histories = result.histories
  const paths = byId("paths")
  paths.replaceChildren()
  byId("route-title").textContent = histories.length === 1 ? "Identified route" : "Competing histories"
  byId("next").hidden = histories.length < 3
  const shown = [histories[comparison]]
  if (histories.length > 1) shown.push(histories[(comparison + 1) % histories.length])
  shown.forEach((history, index) => {
    const group = element("div", undefined, "path")
    group.append(element("h3", "History " + (index ? "B" : "A")))
    for (const run of history.runs) {
      const route = element("div", undefined, "route")
      const stops = [current.lot, run.id + " · " + run.shift, run.lot, run.dispatches.map(d => d.city).join(", ")]
      for (const stop of stops) route.append(element("span", stop))
      group.append(route)
    }
    paths.append(group)
  })
}

function renderLog() {
  const log = byId("timeline")
  log.replaceChildren()
  if (!evidence.length) {
    log.append(element("p", "No records entered yet. Add a mixer or shift log from the investigation.", "message"))
    return
  }
  evidence.forEach((entry, index) => {
    const row = element("div", undefined, "log-row")
    row.append(element("h3", names[entry.type]), element("span", entry.values.join(" + ")))
    if (index === evidence.length - 1) {
      row.append(button("Undo entry", "outline", () => {
        evidence.pop()
        render()
      }))
    }
    log.append(row)
  })
}

function openRecord(record) {
  activeRecord = record.type
  byId("record-title").textContent = names[activeRecord]
  byId("instructions").textContent = activeRecord === "mixer"
    ? "Select every run listed for " + current.lot + " in the complete mixer log."
    : "Select every shift listed for " + current.lot + " in the complete shift log."
  byId("error").textContent = ""
  const values = activeRecord === "mixer" ? current.runs.map(run => run.id)
    : [...new Set(current.runs.map(run => run.shift))].sort()
  byId("options").replaceChildren(...values.map(value => {
    const label = element("label")
    const input = element("input")
    input.type = "checkbox"
    input.value = value
    label.append(input, value)
    return label
  }))
  byId("record-dialog").showModal()
}

byId("record-form").onsubmit = event => {
  event.preventDefault()
  const values = Array.from(document.querySelectorAll("#options input:checked"), input => input.value)
  const entry = { type: activeRecord, values }
  try {
    solve(current.runs, current.count, [...evidence, entry])
    evidence.push(entry)
    byId("record-dialog").close()
    render()
  } catch (error) {
    byId("error").textContent = error.message
  }
}

function parseCase(form) {
  const data = new FormData(form)
  const ingredient = data.get("ingredient").trim()
  const lot = data.get("lot").trim()
  const count = Number(data.get("count"))
  if (!ingredient || !lot) throw new Error("Enter the ingredient and lot ID.")
  const runs = new Map()
  let total = 0
  for (const [i, line] of data.get("data").trim().split(/\r?\n/).entries()) {
    if (!line.trim()) continue
    const fields = line.split(",").map(value => value.trim())
    const [id, shift, finished, city, quantity] = fields
    const packets = Number(quantity)
    total += packets
    if (fields.length !== 5 || fields.some(value => !value) || !/^\d+$/.test(quantity) || packets < 1 || !Number.isSafeInteger(total)) {
      throw new Error("Check line " + (i + 1) + ". Use five fields and a positive whole packet count.")
    }
    if (!runs.has(id)) runs.set(id, { id, shift, lot: finished, packets: 0, dispatches: [] })
    const run = runs.get(id)
    if (run.shift !== shift || run.lot !== finished) throw new Error("Check the shift and finished lot for " + id + ".")
    run.packets += packets
    run.dispatches.push({ city, packets })
  }
  return { ingredient, lot, count, runs: [...runs.values()] }
}

function start(next) {
  solve(next.runs, next.count)
  current = next
  evidence = []
  showLog(false)
  render()
}

byId("case-form").onsubmit = event => {
  event.preventDefault()
  try {
    start(parseCase(event.target))
    byId("case-dialog").close()
  } catch (error) {
    byId("case-error").textContent = error.message
  }
}

byId("export").onclick = () => {
  const rows = [["Ingredient", "Ingredient lot", "Run", "Finished lot", "Destination", "Packets", "Exposure"]]
  for (const row of distribution()) rows.push([current.ingredient, current.lot, ...row])
  const quote = value => {
    const text = String(value)
    const prefix = /^[=+@\-\t\r\n]/.test(text) ? "'" : ""
    return '"' + prefix + text.replaceAll('"', '""') + '"'
  }
  const csv = rows.map(row => row.map(quote).join(",")).join("\r\n")
  const link = element("a")
  link.href = URL.createObjectURL(new Blob(["\ufeff", csv], { type: "text/csv;charset=utf-8" }))
  link.download = "recall-lens-distribution.csv"
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}

byId("investigation").onclick = () => showLog(false)
byId("evidence").onclick = () => showLog(true)
byId("next").onclick = () => {
  comparison = (comparison + 1) % result.histories.length
  renderPaths()
}
byId("new").onclick = () => {
  byId("case-error").textContent = ""
  byId("case-dialog").showModal()
}
byId("reset").onclick = () => start(demo)
for (const cancel of document.querySelectorAll(".cancel")) cancel.onclick = () => cancel.closest("dialog").close()
render()
