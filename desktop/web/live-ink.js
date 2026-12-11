'use strict';

// Canvas coordinates and widths are in the student's logical viewport, including the eraser.
function createLiveInk(canvas, onChange) {
  const ctx = canvas.getContext('2d');
  const strokes = new Map();
  let stream = null;
  let reconnect = null;
  let status = null;
  let revision = -1;
  let hasCanvas = false;

  function erasePixels() {
    ctx.save();
    ctx.resetTransform();
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.restore();
  }

  function clearCanvas() {
    revision = -1;
    hasCanvas = false;
    canvas.hidden = true;
    strokes.clear();
    erasePixels();
  }

  function draw(stroke, from) {
    const points = stroke.points;
    if (from >= points.length) return;
    const start = points[Math.max(0, from - 1)];
    const width = stroke.tool === 'eraser' ? 26 : (stroke.width ?? 2.25);
    const color = stroke.tool === 'eraser' ? '#ffffff' : (stroke.color ?? '#23352f');
    ctx.strokeStyle = ctx.fillStyle = color;
    ctx.lineWidth = width;
    ctx.lineCap = ctx.lineJoin = 'round';
    if (from === 0) {
      ctx.beginPath();
      ctx.arc(start.x, start.y, width / 2, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.beginPath();
    ctx.moveTo(start.x, start.y);
    for (let i = Math.max(1, from); i < points.length; i++) ctx.lineTo(points[i].x, points[i].y);
    ctx.stroke();
  }

  function redraw() {
    erasePixels();
    for (const stroke of strokes.values()) draw(stroke, 0);
  }

  function restore(snapshot) {
    strokes.clear();
    const scale = Math.min(2, 2048 / Math.max(1, snapshot.width, snapshot.height));
    canvas.width = Math.max(1, Math.round(snapshot.width * scale));
    canvas.height = Math.max(1, Math.round(snapshot.height * scale));
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    for (const stroke of snapshot.strokes) strokes.set(stroke.id, stroke);
    redraw();
    hasCanvas = snapshot.width > 0 && snapshot.height > 0;
  }

  function apply(ops) {
    for (const op of ops) {
      if (op.type === 'begin') {
        if (strokes.has(op.id)) throw new Error('duplicate stroke');
        strokes.set(op.id, {tool: op.tool, color: op.color, width: op.width, points: []});
      } else if (op.type === 'undo') {
        if (!strokes.delete(op.id)) throw new Error('unknown stroke');
        redraw();
      } else if (op.type === 'points') {
        const stroke = strokes.get(op.id);
        if (!stroke) throw new Error('missing stroke');
        const from = stroke.points.length;
        for (const point of op.points) stroke.points.push(point);
        draw(stroke, from);
      }
    }
  }

  function update(data) {
    if (!data.active || status?.shareId !== data.shareId) clearCanvas();
    if (data.active && data.snapshot) {
      restore(data.snapshot);
      revision = data.seq;
    } else if (data.active && data.ops && data.seq > revision) {
      // The server sends a snapshot on stream gaps. Idle tablet heartbeats share the same sequence.
      if (!hasCanvas) throw new Error('snapshot required');
      apply(data.ops);
      revision = data.seq;
    }
    status = data;
    canvas.hidden = !hasCanvas;
    onChange(status, hasCanvas);
  }

  function start() {
    if (stream || reconnect !== null) return;
    const source = new EventSource('/api/live/events');
    stream = source;
    source.addEventListener('live', event => {
      if (source !== stream) return;
      try { update(JSON.parse(event.data)); }
      catch {
        stop();
        reconnect = setTimeout(() => { reconnect = null; start(); }, 300);
      }
    });
    source.onerror = () => {
      if (source !== stream) return;
      clearCanvas();
      status = null;
      onChange(null, false);
    };
  }

  function stop() {
    clearTimeout(reconnect);
    reconnect = null;
    stream?.close();
    stream = null;
    clearCanvas();
    status = null;
    onChange(null, false);
  }
  return {start, stop, refresh: () => onChange(status, hasCanvas)};
}
