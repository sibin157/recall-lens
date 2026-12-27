// Each history is a set of runs that used the investigated lot.
// Runs have fixed yields and each dispatch belongs to exactly one run.
function solve(runs, count, evidence = []) {
  if (!Number.isInteger(count) || count < 1 || count > runs.length || runs.length > 16) {
    throw new Error("Choose 1–16 runs and a valid number of affected runs.")
  }
  const histories = []
  function visit(start, selected) {
    if (selected.length === count) {
      const answers = {
        mixer: selected.map(run => run.id),
        shift: [...new Set(selected.map(run => run.shift))].sort()
      }
      if (evidence.every(entry => JSON.stringify(answers[entry.type]) === JSON.stringify(entry.values))) {
        histories.push({ runs: selected, answers })
      }
      return
    }
    for (let i = start; i <= runs.length - (count - selected.length); i++) {
      visit(i + 1, [...selected, runs[i]])
    }
  }
  visit(0, [])
  if (!histories.length) throw new Error("This entry conflicts with the existing evidence. Check the record before applying it.")

  const appearances = new Map()
  for (const history of histories) {
    for (const run of history.runs) {
      appearances.set(run, (appearances.get(run) || 0) + 1)
    }
  }
  const scope = runs.filter(run => appearances.has(run))
  const packets = items => items.reduce((total, run) => total + run.packets, 0)
  const total = packets(scope)
  const ranking = []
  for (const type of ["mixer", "shift"]) {
    if (evidence.some(entry => entry.type === type)) continue
    const groups = new Map()
    for (const history of histories) {
      const values = history.answers[type]
      const key = JSON.stringify(values)
      if (!groups.has(key)) groups.set(key, { values, runs: new Set() })
      const group = groups.get(key)
      for (const run of history.runs) group.runs.add(run)
    }
    const outcomes = Array.from(groups.values(), group => ({
      values: group.values,
      packets: packets([...group.runs])
    })).sort((a, b) => b.packets - a.packets)
    const worst = outcomes[0].packets
    ranking.push({ type, outcomes, worst, reduction: total - worst })
  }
  ranking.sort((a, b) => b.reduction - a.reduction)
  return { histories, appearances, scope, total, ranking }
}

if (typeof module !== "undefined") module.exports = { solve }
