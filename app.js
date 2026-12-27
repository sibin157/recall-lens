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
const offline = location.protocol === "file:"
let storedCase
let pending = false
let auth
let accessToken

function caseDefinition(input) {
  return {
    ingredient: input.ingredient, lot: input.lot, affected_count: input.count,
    runs: input.runs.map(({ id, shift, lot }) => ({ id, shift, lot })),
    shipments: input.runs.flatMap(run => run.dispatches.map((dispatch, index) => ({
      id: run.id + "-" + (index + 1), candidates: [run.id],
      destination: dispatch.city, packets: dispatch.packets
    })))
  }
}

function restoreCase(data) {
  const runs = data.runs.map(run => {
    const dispatches = data.shipments.filter(s => s.candidates[0] === run.id)
      .map(s => ({ city: s.destination, packets: s.packets }))
    return { ...run, dispatches, packets: dispatches.reduce((sum, d) => sum + d.packets, 0) }
  })
  return { ingredient: data.ingredient, lot: data.lot, count: data.affected_count, runs }
}

function fromServer(data) {
  const runs = new Map(current.runs.map(run => [run.id, run]))
  const appearances = new Map()
  for (const shipment of data.distribution) {
    const run = runs.get(shipment.possible_origins[0])
    appearances.set(run, shipment.exposure === "confirmed" ? data.history_count : 1)
  }
  return {
    total: data.packets_in_scope, count: data.history_count, appearances,
    scope: current.runs.filter(run => appearances.has(run)),
    histories: data.histories.map(history => ({
      runs: Object.keys(history.affected_runs).map(id => runs.get(id))
    })),
    ranking: data.ranking.map(row => ({
      type: row.record, reduction: row.guaranteed_reduction,
      worst: row.worst_packets, outcomes: row.outcomes
    }))
  }
}

async function requestCase(url, body, download = false) {
  const headers = {}
  if (accessToken) headers.Authorization = "Bearer " + accessToken
  if (body) headers["Content-Type"] = "application/json"
  const response = await fetch(url, {
    method: body ? "POST" : "GET", headers, body: body ? JSON.stringify(body) : undefined
  })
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

function acceptCase(data, input) {
  current = input
  storedCase = data
  sessionStorage.setItem("recallCase", JSON.stringify({ id: data.id, demo: current === demo }))
  evidence = data.evidence.map(entry => ({ type: entry.record, values: entry.values }))
  render()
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
    result.appearances.get(run) === result.count ? "Confirmed" : "Possible"
  ]))
}

function render() {
  result = offline ? solve(current.runs, current.count, evidence) : fromServer(storedCase.result)
  if (offline) result.count = result.histories.length
  comparison = 0
  const rows = distribution()
  const resolved = result.count === 1
  byId("case-label").textContent = current === demo ? "Demo case   /   Openverse" : "Custom case"
  byId("title").textContent = current.ingredient + " · Lot " + current.lot
  byId("summary").textContent = current.count + " of " + current.runs.length + " production runs used this ingredient lot."
  byId("entries").textContent = evidence.length
  byId("reset").textContent = current === demo ? "Reset demo" : "Load demo"
  byId("status").textContent = resolved ? "Route identified" : "Under investigation"
  byId("status").classList.toggle("resolved", resolved)
  byId("packets").textContent = number(result.total)
  byId("shipments").textContent = number(rows.length)
  byId("histories").textContent = number(result.count)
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
  if (result.count === 1) {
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
  byId("next").hidden = result.count < 3
  const shown = offline ? [histories[comparison]] : histories
  if (offline && histories.length > 1) shown.push(histories[(comparison + 1) % histories.length])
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
      row.append(button("Undo entry", "outline", () => runAction(async () => {
        if (offline) {
          evidence.pop()
          render()
        } else {
          const updated = await requestCase("/api/cases/" + storedCase.id + "/undo", { revision: storedCase.revision })
          acceptCase(updated, current)
        }
      })))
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
  byId("preview-result").textContent = ""
  byId("preview").hidden = offline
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

function selectedValues() {
  return Array.from(document.querySelectorAll("#options input:checked"), input => input.value)
}

byId("options").onchange = () => {
  byId("preview-result").textContent = ""
  byId("error").textContent = ""
}
byId("preview").onclick = () => runAction(async () => {
  const values = selectedValues()
  const data = await requestCase("/api/cases/" + storedCase.id + "/preview", {
    revision: storedCase.revision, record: activeRecord, values
  })
  if (JSON.stringify(values) !== JSON.stringify(selectedValues())) return
  const reduction = result.total - data.result.packets_in_scope
  byId("preview-result").textContent = number(data.result.packets_in_scope) +
    " packets would remain in scope. " + number(reduction) + " would be ruled out."
}, "error")

byId("record-form").onsubmit = event => {
  event.preventDefault()
  const values = selectedValues()
  const entry = { type: activeRecord, values }
  runAction(async () => {
    if (offline) {
      solve(current.runs, current.count, [...evidence, entry])
      evidence.push(entry)
      render()
    } else {
      const updated = await requestCase("/api/cases/" + storedCase.id + "/evidence", {
        revision: storedCase.revision, record: activeRecord, values
      })
      acceptCase(updated, current)
    }
    byId("record-dialog").close()
  }, "error")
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

async function start(next) {
  if (offline) {
    solve(next.runs, next.count)
    current = next
    evidence = []
    render()
  } else {
    const created = await requestCase("/api/cases", caseDefinition(next))
    acceptCase(created, next)
  }
  showLog(false)
}

byId("case-form").onsubmit = event => {
  event.preventDefault()
  runAction(async () => {
    await start(parseCase(event.target))
    byId("case-dialog").close()
  }, "case-error")
}

byId("export").onclick = () => runAction(async () => {
  if (!offline) {
    if (storedCase) downloadCsv(await requestCase("/api/cases/" + storedCase.id + "/distribution.csv", null, true))
    return
  }
  const rows = [["Ingredient", "Ingredient lot", "Run", "Finished lot", "Destination", "Packets", "Exposure"]]
  for (const row of distribution()) rows.push([current.ingredient, current.lot, ...row])
  const quote = value => {
    const text = String(value)
    const prefix = /^[=+@\-\t\r\n]/.test(text) ? "'" : ""
    return '"' + prefix + text.replaceAll('"', '""') + '"'
  }
  const csv = rows.map(row => row.map(quote).join(",")).join("\r\n")
  downloadCsv(new Blob(["\ufeff", csv], { type: "text/csv;charset=utf-8" }))
})

function downloadCsv(blob) {
  const link = element("a")
  link.href = URL.createObjectURL(blob)
  link.download = "recall-lens-distribution.csv"
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}

byId("investigation").onclick = () => showLog(false)
byId("evidence").onclick = () => showLog(true)
byId("next").onclick = () => runAction(async () => {
  const next = (comparison + 1) % result.count
  if (!offline) {
    const updated = await requestCase("/api/cases/" + storedCase.id + "?offset=" + next)
    acceptCase(updated, current)
  }
  comparison = next
  renderPaths()
})
byId("new").onclick = () => {
  byId("case-error").textContent = ""
  byId("case-dialog").showModal()
}
byId("reset").onclick = () => runAction(() => start(demo))
for (const cancel of document.querySelectorAll(".cancel")) cancel.onclick = () => cancel.closest("dialog").close()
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
  if (offline) return start(demo)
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
  if (!saved) return start(demo)
  const data = await requestCase("/api/cases/" + saved.id)
  acceptCase(data, saved.demo ? demo : restoreCase(data.case))
})
