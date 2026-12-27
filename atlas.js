// Project the actual destination coordinates. Run nodes sit outside the map
// because the case does not supply a physical factory location.
function atlasPoints(shipments) {
  const points = []
  const seen = new Set()
  for (const shipment of shipments) {
    const key = shipment.destination.trim().toLowerCase()
    const position = Object.hasOwn(cityLocations, key) ? cityLocations[key] : null
    if (!position || seen.has(key) || shipments.length > 10) return null
    seen.add(key)
    points.push({ shipment, lon: position[0], lat: position[1] })
  }
  return points
}

function drawAtlas(points, result, inspect) {
  const canvas = document.getElementById("terrain")
  const pins = document.getElementById("pins")
  const { width, height } = canvas.getBoundingClientRect()
  if (!width || !height) return
  const pixelRatio = Math.min(window.devicePixelRatio || 1, 2)
  canvas.width = width * pixelRatio
  canvas.height = height * pixelRatio
  const ctx = canvas.getContext("2d")
  ctx.scale(pixelRatio, pixelRatio)
  const xs = points.map(p => p.lon)
  const ys = points.map(p => p.lat)
  const centerX = (Math.max(...xs) + Math.min(...xs)) / 2
  const centerY = (Math.max(...ys) + Math.min(...ys)) / 2
  const stretch = Math.cos(centerY * Math.PI / 180)
  const scale = Math.min((width * .52) / Math.max(5.8, Math.max(...xs) - Math.min(...xs)),
    (height * .65) / Math.max(7.4, Math.max(...ys) - Math.min(...ys)))
  const project = (lon, lat) => [
    width * .61 + (lon - centerX) * scale * stretch,
    height * .5 - (lat - centerY) * scale
  ]
  const coast = new Path2D()
  for (const ring of land) {
    ring.forEach(([lon, lat], index) => {
      const [x, y] = project(lon, lat)
      if (!index) coast.moveTo(x, y)
      else coast.lineTo(x, y)
    })
    coast.closePath()
  }
  ctx.fillStyle = "#142638"
  ctx.fill(coast)
  ctx.save()
  ctx.clip(coast)
  // A fine stipple layer reads as land at all zoom levels.
  for (let y = 0; y < height; y += 4) {
    for (let x = 0; x < width; x += 4) {
      const density = .5 + .25 * Math.sin(x * .019 + Math.cos(y * .031)) +
        .2 * Math.sin(y * .056 + x * .033)
      ctx.fillStyle = "rgba(121,175,206," + (.24 + density * .34) + ")"
      ctx.fillRect(x, y, 1.35, 1.35)
    }
  }
  ctx.restore()
  ctx.strokeStyle = "#6cabc68c"
  ctx.lineWidth = 1
  ctx.stroke(coast)
  ctx.globalCompositeOperation = "source-over"
  ctx.strokeStyle = "#a5c9e210"
  ctx.beginPath()
  for (let x = 0; x < width; x += 64) {
    ctx.moveTo(x, 0)
    ctx.lineTo(x, height)
  }
  for (let y = 0; y < height; y += 64) {
    ctx.moveTo(0, y)
    ctx.lineTo(width, y)
  }
  ctx.stroke()
  const active = new Map(result.distribution.map(s => [s.id, s]))
  const latitudes = new Map()
  for (const point of points) {
    for (const id of active.get(point.shipment.id)?.possible_origins || []) {
      const group = latitudes.get(id) || []
      group.push(point.lat)
      latitudes.set(id, group)
    }
  }
  const average = values => values.reduce((sum, value) => sum + value, 0) / values.length
  const origins = [...latitudes.keys()].sort((a, b) => average(latitudes.get(b)) - average(latitudes.get(a)))
  const markers = points.map(point => project(point.lon, point.lat))
  const left = width * .12
  const links = []
  const labels = []
  pins.replaceChildren()
  for (const [i, id] of origins.entries()) {
    const y = height * (i + 1) / (origins.length + 1)
    const label = document.createElement("span")
    label.className = "run-anchor"
    label.textContent = id
    label.style.left = left + "px"
    label.style.top = y + "px"
    pins.append(label)
  }
  for (const { shipment, lon, lat } of points) {
    const [x, y] = project(lon, lat)
    const row = active.get(shipment.id)
    const status = row?.exposure || "excluded"
    const color = status === "confirmed" ? "#68f2cf" : status === "possible" ? "#ffad68" : "#7b90a2"
    for (const id of row?.possible_origins || []) {
      const sy = height * (origins.indexOf(id) + 1) / (origins.length + 1)
      const bend = Math.min(70, (x - left) * .18)
      links.push({ x, y, sy, bend, color, status })
    }
    const pin = document.createElement("button")
    pin.className = "pin " + status
    pin.style.left = x + "px"
    pin.style.top = y + "px"
    pin.setAttribute("aria-label", shipment.destination + ", " + shipment.id + ", " + status)
    pin.onclick = () => inspect(shipment, row)
    const label = document.createElement("span")
    label.textContent = shipment.destination
    pin.append(label)
    pins.append(pin)
    const labelWidth = label.offsetWidth
    const labelHeight = label.offsetHeight
    const options = [[14, -labelHeight / 2], [-labelWidth / 2, -labelHeight - 14],
      [-labelWidth / 2, 14], [-labelWidth - 14, -labelHeight / 2]]
    const choice = options.find(([dx, dy]) => {
      const a = x + dx
      const b = y + dy
      return a >= left + 24 && a + labelWidth < width - 4 && b > 0 && b + labelHeight < height &&
        !markers.some(([px, py]) => px > a - 12 && px < a + labelWidth + 12 && py > b - 12 && py < b + labelHeight + 12) &&
        !labels.some(l => a < l.right + 6 && a + labelWidth + 6 > l.left && b < l.bottom + 6 && b + labelHeight + 6 > l.top)
    })
    if (choice) {
      const [dx, dy] = choice
      label.style.left = 18 + dx + "px"
      label.style.top = 18 + dy + "px"
      labels.push({left: x + dx, top: y + dy, right: x + dx + labelWidth, bottom: y + dy + labelHeight})
    } else {
      label.hidden = true
    }
  }
  const background = document.createElement("canvas")
  background.width = canvas.width
  background.height = canvas.height
  background.getContext("2d").drawImage(canvas, 0, 0)
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches
  let frame
  let start
  function paint(now) {
    start ??= now
    const elapsed = now - start
    ctx.clearRect(0, 0, width, height)
    ctx.drawImage(background, 0, 0, width, height)
    for (const [index, link] of links.entries()) {
      const { x, y, sy, bend, color, status } = link
      const cx = (x + left) / 2
      const cy = (y + sy) / 2 - bend
      ctx.beginPath()
      ctx.moveTo(left, sy)
      ctx.quadraticCurveTo(cx, cy, x, y)
      ctx.lineWidth = status === "confirmed" ? 2 : 1.3
      ctx.strokeStyle = color
      ctx.globalAlpha = .76
      ctx.setLineDash(status === "possible" ? [4, 5] : [])
      ctx.stroke()
      ctx.setLineDash([])
      ctx.globalAlpha = 1
      if (reduced) continue
      const t = ((elapsed / 2300) + index * .19) % 1
      const dx = (1 - t) ** 2 * left + 2 * (1 - t) * t * cx + t ** 2 * x
      const dy = (1 - t) ** 2 * sy + 2 * (1 - t) * t * cy + t ** 2 * y
      ctx.fillStyle = color
      ctx.shadowColor = color
      ctx.shadowBlur = 9
      ctx.beginPath()
      ctx.arc(dx, dy, 2.8, 0, Math.PI * 2)
      ctx.fill()
      ctx.shadowBlur = 0
    }
    if (!reduced && elapsed < 5000 && !document.hidden) frame = requestAnimationFrame(paint)
  }
  paint(performance.now())
  return () => cancelAnimationFrame(frame)
}
