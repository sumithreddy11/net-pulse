// The 3D picture of the network: switches as boxes, hosts as spheres. Needs WebGL.

/* global THREE */

const COLOR = {
  active: 0x3b8eff,
  silent: 0x3a3a3a,
  busy: 0x3b8eff,
  idle: 0x3a3a3a,
  noData: 0xf5a623,
  route: 0xa277ff,
  host: 0x22c493,
  selected: 0xffffff,
};
const BUSY_KBPS = 50;
const ZOOM_LIMITS = [4, 60];

function label(text, width, height) {
  const canvas = document.createElement("canvas");
  canvas.width = 96;
  canvas.height = 32;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#000";
  ctx.fillRect(0, 0, 96, 32);
  ctx.font = "bold 28px monospace";
  ctx.fillStyle = "#ededed";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(text, 48, 17);
  const material = new THREE.MeshBasicMaterial({ map: new THREE.CanvasTexture(canvas) });
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(width, height), material);
  mesh.userData.facesCamera = true;
  return mesh;
}

function switchShape(node, color) {
  const group = new THREE.Group();
  const box = new THREE.BoxGeometry(1.4, 0.5, 0.9);
  group.add(new THREE.Mesh(box, new THREE.MeshBasicMaterial({ color: 0x0d1120 })));
  group.add(
    new THREE.LineSegments(new THREE.EdgesGeometry(box), new THREE.LineBasicMaterial({ color })),
  );
  const text = label(node.label, 1.2, 0.4);
  text.position.y = 0.6;
  group.add(text);
  return group;
}

function hostShape(node, color) {
  const group = new THREE.Group();
  const material = new THREE.MeshBasicMaterial({ color, wireframe: true });
  group.add(new THREE.Mesh(new THREE.SphereGeometry(0.3, 8, 6), material));
  const text = label(node.label, 0.9, 0.3);
  text.position.y = 0.5;
  group.add(text);
  return group;
}

function dispose(object) {
  object.traverse(({ geometry, material }) => {
    geometry?.dispose();
    material?.map?.dispose();
    material?.dispose();
  });
}

export function createView(canvas, { onNode, onLink }) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 300);
  let start = { theta: 0.15, phi: 0.95, radius: 18, x: 0, y: 0, z: 2 };
  let position = { ...start };
  let places = {};
  let drawn = [];
  let selected = null;
  let last = null;

  function render() {
    const { theta, phi, radius, x, y, z } = position;
    camera.position.set(
      x + radius * Math.sin(phi) * Math.sin(theta),
      y + radius * Math.cos(phi),
      z + radius * Math.sin(phi) * Math.cos(theta),
    );
    camera.lookAt(x, y, z);
    scene.traverse((object) => {
      if (object.userData.facesCamera) object.quaternion.copy(camera.quaternion);
    });
    renderer.render(scene, camera);
  }

  function resize() {
    const { clientWidth: width, clientHeight: height } = canvas;
    if (!width || !height) return;
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    render();
  }

  function rebuild() {
    const [topology, state] = last;
    drawn.forEach((object) => {
      scene.remove(object);
      dispose(object);
    });
    drawn = [];
    const add = (object, data) => {
      Object.assign(object.userData, data);
      scene.add(object);
      drawn.push(object);
    };

    for (const link of topology.links) {
      const ends = [link.source, link.target];
      if (!ends.every((id) => places[id])) continue;
      let color = state.linkRate(link) > BUSY_KBPS ? COLOR.busy : COLOR.idle;
      if (ends.some((id) => id[0] === "s" && !state.isActive(id))) color = COLOR.noData;
      if (state.isRoute(link)) color = COLOR.route;
      if (selected === `${link.source}|${link.target}`) color = COLOR.selected;
      const points = ends.map((id) => new THREE.Vector3(...places[id]));
      const geometry = new THREE.BufferGeometry().setFromPoints(points);
      add(new THREE.Line(geometry, new THREE.LineBasicMaterial({ color })), { link });
    }
    for (const node of topology.nodes) {
      if (!places[node.id]) continue;
      const isSwitch = node.type === "switch";
      let color = isSwitch ? (state.isActive(node.id) ? COLOR.active : COLOR.silent) : COLOR.host;
      if (selected === node.id) color = COLOR.selected;
      const shape = isSwitch ? switchShape(node, color) : hostShape(node, color);
      shape.position.set(...places[node.id]);
      add(shape, { node: node.id });
    }
    render();
  }

  function pick(event) {
    const box = canvas.getBoundingClientRect();
    const pointer = {
      x: ((event.clientX - box.left) / box.width) * 2 - 1,
      y: 1 - ((event.clientY - box.top) / box.height) * 2,
    };
    const ray = new THREE.Raycaster();
    ray.params.Line.threshold = 0.15;
    ray.setFromCamera(pointer, camera);
    const hits = ray.intersectObjects(drawn, true).map((hit) => hit.object);
    const owner = (object) => (object.userData.node || !object.parent ? object : owner(object.parent));
    const node = hits.map((hit) => owner(hit).userData.node).find(Boolean);
    const link = hits.map((hit) => hit.userData.link).find(Boolean);
    if (node) onNode((selected = node));
    else if (link) {
      selected = `${link.source}|${link.target}`;
      onLink(link);
    } else selected = null;
    rebuild();
  }

  function zoom(factor) {
    position.radius = Math.min(ZOOM_LIMITS[1], Math.max(ZOOM_LIMITS[0], position.radius * factor));
    render();
  }

  function listen() {
    const pointers = new Map();
    let moved = false;
    canvas.addEventListener("pointerdown", (event) => {
      canvas.setPointerCapture(event.pointerId);
      if (!pointers.size) moved = false;
      pointers.set(event.pointerId, event);
    });
    canvas.addEventListener("pointermove", (event) => {
      const before = pointers.get(event.pointerId);
      if (!before) return;
      const dx = event.clientX - before.clientX;
      const dy = event.clientY - before.clientY;
      if (Math.abs(dx) + Math.abs(dy) < 2 && !moved) return;
      moved = true;
      if (pointers.size === 2) {
        const other = [...pointers.values()].find((p) => p.pointerId !== event.pointerId);
        const distance = (p) => Math.hypot(p.clientX - other.clientX, p.clientY - other.clientY);
        zoom(distance(before) / Math.max(1, distance(event)));
      } else if (event.shiftKey) {
        position.x -= dx * 0.02;
        position.y += dy * 0.02;
      } else {
        position.theta -= dx * 0.01;
        position.phi = Math.min(2.9, Math.max(0.15, position.phi - dy * 0.01));
      }
      pointers.set(event.pointerId, event);
      render();
    });
    canvas.addEventListener("pointerup", (event) => {
      pointers.delete(event.pointerId);
      if (!moved && !pointers.size) pick(event);
    });
    canvas.addEventListener("pointercancel", (event) => pointers.delete(event.pointerId));
    canvas.addEventListener(
      "wheel",
      (event) => {
        event.preventDefault();
        zoom(1 + event.deltaY * 0.001);
      },
      { passive: false },
    );
    window.addEventListener("resize", resize);
  }

  listen();
  return {
    zoom,
    setLayout({ np, cam }) {
      places = np;
      start = { theta: 0.15, phi: 0.95, radius: cam.radius, x: cam.tx, y: cam.ty, z: cam.tz };
      position = { ...start };
    },
    update(topology, state) {
      last = [topology, state];
      resize();
      rebuild();
    },
    reset() {
      position = { ...start };
      render();
    },
  };
}
