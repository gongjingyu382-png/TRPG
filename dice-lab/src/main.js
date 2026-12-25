import * as THREE from 'three';
import * as CANNON from 'cannon-es';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';
import paper1Url from '../assets/羊皮纸1.png?url';
import paper2Url from '../assets/羊皮纸2.png?url';
import paper3Url from '../assets/羊皮纸3.png?url';
import paper4Url from '../assets/羊皮纸4.png?url';
import stackPaperUrl from '../assets/一叠羊皮纸.png?url';

// 基础场景
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x17181c);

const camera = new THREE.PerspectiveCamera(
  45,
  window.innerWidth / window.innerHeight,
  0.1,
  100
);
camera.position.set(0, 8, 16);
camera.lookAt(0, 0, 0);

const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.setPixelRatio(window.devicePixelRatio);
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.1;
document.querySelector('#app').appendChild(renderer.domElement);

const pmremGenerator = new THREE.PMREMGenerator(renderer);
scene.environment = pmremGenerator.fromScene(new RoomEnvironment(), 0.04).texture;
scene.environmentIntensity = 0.3;

// 灯光
const ambientLight = new THREE.AmbientLight(0xffffff, 0.35);
scene.add(ambientLight);

const directionLight = new THREE.DirectionalLight(0xffffff, 0.85);
directionLight.position.set(6, 10, 6);
directionLight.castShadow = true;
directionLight.shadow.mapSize.set(1024, 1024);
directionLight.shadow.camera.left = -10;
directionLight.shadow.camera.right = 10;
directionLight.shadow.camera.top = 10;
directionLight.shadow.camera.bottom = -10;
directionLight.shadow.camera.near = 1;
directionLight.shadow.camera.far = 40;
scene.add(directionLight);

// 托盘尺寸
const TRAY_HALF = 7.0;
const WALL_HEIGHT = 4.0;
const WALL_THICKNESS = 0.3;
const WALL_LENGTH = TRAY_HALF * 2 + WALL_THICKNESS;

function makeTableTexture() {
  const size = 2048;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');

  ctx.fillStyle = '#35584a';
  ctx.fillRect(0, 0, size, size);

  const cells = 16;
  const step = size / cells;
  ctx.strokeStyle = '#4f8a73';
  ctx.lineWidth = 5;
  for (let i = 0; i <= cells; i++) {
    ctx.beginPath();
    ctx.moveTo(i * step, 0);
    ctx.lineTo(i * step, size);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(0, i * step);
    ctx.lineTo(size, i * step);
    ctx.stroke();
  }

  ctx.strokeStyle = '#6aa88c';
  ctx.lineWidth = 18;
  ctx.strokeRect(9, 9, size - 18, size - 18);

  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

// 地面（托盘底）
const groundGeo = new THREE.PlaneGeometry(WALL_LENGTH, WALL_LENGTH);
const groundMat = new THREE.MeshStandardMaterial({
  map: makeTableTexture(),
  roughness: 0.85,
});
const groundMesh = new THREE.Mesh(groundGeo, groundMat);
groundMesh.rotation.x = -Math.PI / 2;
groundMesh.receiveShadow = true;
scene.add(groundMesh);

// 物理世界
const world = new CANNON.World({ gravity: new CANNON.Vec3(0, -9.82, 0) });
world.allowSleep = true;

const diceMaterial = new CANNON.Material('dice');
const wallMaterial = new CANNON.Material('wall');
const groundMaterial = new CANNON.Material('ground');
world.defaultContactMaterial.friction = 0.3;
world.defaultContactMaterial.restitution = 0.15;
const diceGroundCM = new CANNON.ContactMaterial(diceMaterial, groundMaterial, {
  friction: 0.35,
  restitution: 0.4,
});
const diceWallCM = new CANNON.ContactMaterial(diceMaterial, wallMaterial, {
  friction: 0.08,
  restitution: 0.85,
});
const diceDiceCM = new CANNON.ContactMaterial(diceMaterial, diceMaterial, {
  friction: 0.08,
  restitution: 0.65,
});
world.addContactMaterial(diceGroundCM);
world.addContactMaterial(diceWallCM);
world.addContactMaterial(diceDiceCM);

const groundBody = new CANNON.Body({
  mass: 0,
  shape: new CANNON.Plane(),
});
groundBody.quaternion.setFromEuler(-Math.PI / 2, 0, 0);
groundBody.material = groundMaterial;
world.addBody(groundBody);

function addWall(x, z, sizeX, sizeZ) {
  const body = new CANNON.Body({
    mass: 0,
    shape: new CANNON.Box(new CANNON.Vec3(sizeX / 2, WALL_HEIGHT / 2, sizeZ / 2)),
  });
  body.position.set(x, WALL_HEIGHT / 2, z);
  body.material = wallMaterial;
  world.addBody(body);
}

addWall(0, -TRAY_HALF, WALL_LENGTH, WALL_THICKNESS);
addWall(0, TRAY_HALF, WALL_LENGTH, WALL_THICKNESS);
addWall(-TRAY_HALF, 0, WALL_THICKNESS, WALL_LENGTH);
addWall(TRAY_HALF, 0, WALL_THICKNESS, WALL_LENGTH);

// 骰子尺寸
const DICE_RADIUS = 0.7;
const BOX_SIZE = 1.0;

// 根据面数创建对应形状
function createDiceGeometry(faces, scale = 1) {
  if (faces === 6) {
    return new THREE.BoxGeometry(BOX_SIZE * scale, BOX_SIZE * scale, BOX_SIZE * scale);
  }
  if (faces === 4) {
    return new THREE.TetrahedronGeometry(0.85 * scale, 0);
  }
  if (faces === 8) {
    return new THREE.OctahedronGeometry(DICE_RADIUS * scale, 0);
  }
  if (faces === 12) {
    return new THREE.DodecahedronGeometry(DICE_RADIUS * scale, 0);
  }
  if (faces === 20) {
    return new THREE.IcosahedronGeometry(DICE_RADIUS * scale, 0);
  }

  // d10：先用五角双锥替代，10 个面都能读点
  const vertices = [0, 1, 0, 0, -1, 0];
  for (let i = 0; i < 5; i++) {
    const angle = (i / 5) * Math.PI * 2;
    vertices.push(Math.cos(angle), 0, Math.sin(angle));
  }

  const faceIndices = [];
  for (let i = 0; i < 5; i++) {
    const a = 2 + i;
    const b = 2 + ((i + 1) % 5);
    faceIndices.push(0, b, a);
    faceIndices.push(1, a, b);
  }

  return new THREE.PolyhedronGeometry(vertices, faceIndices, DICE_RADIUS * scale, 0);
}

// 把朝向相同的三角面归成“一个真正的面”，并给每个面编号
function buildFaceGroups(geometry) {
  const pos = geometry.attributes.position;
  const index = geometry.index;
  const tri = new THREE.Triangle();
  const triangleCount = index ? index.count / 3 : pos.count / 3;
  const normals = [];

  for (let t = 0; t < triangleCount; t++) {
    const a = index ? index.getX(t * 3) : t * 3;
    const b = index ? index.getX(t * 3 + 1) : t * 3 + 1;
    const c = index ? index.getX(t * 3 + 2) : t * 3 + 2;

    tri.set(
      new THREE.Vector3(pos.getX(a), pos.getY(a), pos.getZ(a)),
      new THREE.Vector3(pos.getX(b), pos.getY(b), pos.getZ(b)),
      new THREE.Vector3(pos.getX(c), pos.getY(c), pos.getZ(c))
    );

    const normal = tri.getNormal(new THREE.Vector3()).normalize();
    normals.push(normal);
  }

  const groups = [];
  for (const normal of normals) {
    let group = groups.find((item) => item.normal.dot(normal) > 0.999);
    if (!group) {
      group = { normal: normal.clone(), count: 0 };
      groups.push(group);
    }
    group.count += 1;
  }

  groups.sort(
    (p, q) => p.normal.x - q.normal.x || p.normal.y - q.normal.y || p.normal.z - q.normal.z
  );
  return groups.map((item, i) => ({ normal: item.normal, value: i + 1 }));
}

// 根据几何体生成物理碰撞形状
function createPhysicsShape(geometry) {
  if (geometry.type === 'BoxGeometry') {
    const half = geometry.parameters.width / 2;
    return new CANNON.Box(new CANNON.Vec3(half, half, half));
  }

  const pos = geometry.attributes.position;
  const index = geometry.index;
  const vertices = [];
  const vertexMap = new Map();

  function addVertex(x, y, z) {
    const key = `${x.toFixed(5)},${y.toFixed(5)},${z.toFixed(5)}`;
    if (vertexMap.has(key)) {
      return vertexMap.get(key);
    }
    const i = vertices.length;
    vertices.push(new CANNON.Vec3(x, y, z));
    vertexMap.set(key, i);
    return i;
  }

  let cx = 0;
  let cy = 0;
  let cz = 0;
  for (let i = 0; i < pos.count; i++) {
    cx += pos.getX(i);
    cy += pos.getY(i);
    cz += pos.getZ(i);
  }
  cx /= pos.count;
  cy /= pos.count;
  cz /= pos.count;
  const center = new THREE.Vector3(cx, cy, cz);

  const faces = [];
  const triangleCount = index ? index.count / 3 : pos.count / 3;
  for (let t = 0; t < triangleCount; t++) {
    const ia = index ? index.getX(t * 3) : t * 3;
    const ib = index ? index.getX(t * 3 + 1) : t * 3 + 1;
    const ic = index ? index.getX(t * 3 + 2) : t * 3 + 2;

    const a = new THREE.Vector3(pos.getX(ia), pos.getY(ia), pos.getZ(ia));
    const b = new THREE.Vector3(pos.getX(ib), pos.getY(ib), pos.getZ(ib));
    const c = new THREE.Vector3(pos.getX(ic), pos.getY(ic), pos.getZ(ic));

    const normal = new THREE.Vector3()
      .subVectors(b, a)
      .cross(new THREE.Vector3().subVectors(c, a));
    const triCenter = new THREE.Vector3()
      .add(a)
      .add(b)
      .add(c)
      .multiplyScalar(1 / 3);
    const outward = new THREE.Vector3().subVectors(triCenter, center);

    const vi = addVertex(a.x, a.y, a.z);
    const vj = addVertex(b.x, b.y, b.z);
    const vk = addVertex(c.x, c.y, c.z);

    if (normal.dot(outward) > 0) {
      faces.push([vi, vj, vk]);
    } else {
      faces.push([vi, vk, vj]);
    }
  }

  return new CANNON.ConvexPolyhedron({ vertices, faces });
}

// 骰子状态
let diceList = [];
let resultSlots = [];
const tray = [];
let hasResult = false;
let settleFrames = 0;

const palette = [0xff6b6b, 0x4ecdc4, 0xffd166, 0x9d4edd, 0x4dabf7, 0xf783ac];
const up = new THREE.Vector3(0, 1, 0);
const hint = document.querySelector('#hint');
const results = document.querySelector('#results');
const trayLabel = document.querySelector('#tray');
const resultPanel = document.querySelector('#result-panel');
const resultLabel = document.querySelector('#result-label');
const resultBig = document.querySelector('#result-big');
const resultDetail = document.querySelector('#result-detail');
const historyEl = document.querySelector('#history');
const actorLabel = document.querySelector('#actor-label');
const zoneEls = [
  document.querySelector('#zone-0'),
  document.querySelector('#zone-1'),
  document.querySelector('#zone-2'),
  document.querySelector('#zone-3'),
];
const playerColors = ['#ff6b6b', '#4ecdc4', '#ffd166', '#9d4edd'];
const playerNames = ['玩家 1', '玩家 2', '玩家 3', '玩家 4'];
let currentPlayer = 0;
const rand = (min, max) => min + Math.random() * (max - min);
const textureLoader = new THREE.TextureLoader();

function zoneIndexFromPoint(x, y) {
  const width = window.innerWidth;
  const height = window.innerHeight;
  if (y > height * 0.72) return 0;
  if (x > width * 0.72) return 1;
  if (y < height * 0.28) return 2;
  if (x < width * 0.28) return 3;
  return null;
}

function updateActorUI(playerId) {
  currentPlayer = playerId;
  currentSkin = playerSkins[playerId];
  actorLabel.textContent = `当前行动人：${playerNames[playerId]}`;
  actorLabel.style.color = playerColors[playerId];
  zoneEls.forEach((zone, index) => {
    const active = index === playerId;
    zone.classList.toggle('active', active);
    zone.style.borderColor = active
      ? playerColors[index]
      : 'rgba(255, 255, 255, 0.12)';
    zone.style.color = active
      ? playerColors[index]
      : 'rgba(255, 255, 255, 0.45)';
  });
}

function updatePlayerZones() {
  zoneEls.forEach((zone, index) => {
    const result = playerLastResults[index];
    zone.textContent =
      result == null ? playerNames[index] : `${playerNames[index]} · 结果 ${result}`;
  });
}

function describeKinds(kinds) {
  const order = [];
  const counts = new Map();
  for (const kind of kinds) {
    if (!counts.has(kind)) {
      counts.set(kind, 0);
      order.push(kind);
    }
    counts.set(kind, counts.get(kind) + 1);
  }
  return order.map((kind) => `${counts.get(kind)}${kind}`).join(' + ');
}

function addHistory(label, total) {
  const entry = document.createElement('div');
  entry.className = 'entry';
  entry.textContent = `${playerNames[lastRollPlayer]} · ${label} = ${total}`;
  historyEl.prepend(entry);
  while (historyEl.children.length > 12) {
    historyEl.removeChild(historyEl.lastChild);
  }
}

let audioContext = null;
let lastHitTime = 0;
let diceSoundBuffers = [];
let soundLoadingStarted = false;

const diceSoundUrls = [
  '/sounds/kenney_casino-audio/Audio/die-throw-1.ogg',
  '/sounds/kenney_casino-audio/Audio/die-throw-2.ogg',
  '/sounds/kenney_casino-audio/Audio/die-throw-3.ogg',
  '/sounds/kenney_casino-audio/Audio/die-throw-4.ogg',
  '/sounds/kenney_casino-audio/Audio/dice-throw-1.ogg',
  '/sounds/kenney_casino-audio/Audio/dice-throw-2.ogg',
  '/sounds/kenney_casino-audio/Audio/dice-throw-3.ogg',
];

async function loadDiceSounds() {
  if (soundLoadingStarted) return;
  soundLoadingStarted = true;

  try {
    const buffers = await Promise.all(
      diceSoundUrls.map(async (url) => {
        const response = await fetch(url);
        if (!response.ok) throw new Error(url);
        const arrayBuffer = await response.arrayBuffer();
        return audioContext.decodeAudioData(arrayBuffer);
      })
    );
    diceSoundBuffers = buffers;
  } catch (error) {
    console.warn('真实骰子音效加载失败，使用合成音备用', error);
  }
}

function ensureAudio() {
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (!AudioCtx) return null;
  if (!audioContext) {
    audioContext = new AudioCtx();
    loadDiceSounds();
  }
  if (audioContext.state === 'suspended') audioContext.resume();
  return audioContext;
}

function playHit(intensity, surface = 'dice') {
  const ctx = ensureAudio();
  if (!ctx) return;
  const now = performance.now();
  if (now - lastHitTime < 30) return;
  lastHitTime = now;

  const level = Math.max(0, Math.min(1, intensity));
  if (level < 0.04) return;

  if (diceSoundBuffers.length > 0) {
    const buffer =
      diceSoundBuffers[Math.floor(Math.random() * diceSoundBuffers.length)];
    const source = ctx.createBufferSource();
    source.buffer = buffer;

    const gain = ctx.createGain();
    gain.gain.value = 0.12 + level * 0.55;

    source.connect(gain);
    gain.connect(ctx.destination);
    source.start(0, Math.random() * 0.04, 0.12 + level * 0.1);
    return;
  }

  const start = ctx.currentTime;

  // 短促噪声：模拟骰子接触瞬间的“啪”
  const noiseBuffer = ctx.createBuffer(
    1,
    Math.floor(ctx.sampleRate * 0.035),
    ctx.sampleRate
  );
  const noiseData = noiseBuffer.getChannelData(0);
  for (let i = 0; i < noiseData.length; i++) {
    const decay = Math.pow(1 - i / noiseData.length, 2.5);
    noiseData[i] = (Math.random() * 2 - 1) * decay;
  }

  const noiseSource = ctx.createBufferSource();
  noiseSource.buffer = noiseBuffer;

  const highpass = ctx.createBiquadFilter();
  highpass.type = 'highpass';
  highpass.frequency.value = surface === 'ground' ? 1000 : 2000;

  const noiseGain = ctx.createGain();
  noiseGain.gain.value = 0.06 + level * 0.24;

  noiseSource.connect(highpass);
  highpass.connect(noiseGain);
  noiseGain.connect(ctx.destination);
  noiseSource.start();

  // 骰子本体共振：几声快速衰减的高频“嗒”
  const partialsBySurface = {
    dice: [3400, 4200, 5000],
    wall: [2600, 3300, 4000],
    ground: [1600, 2100, 2800],
  };
  const partials = partialsBySurface[surface] || partialsBySurface.dice;

  partials.forEach((freq, index) => {
    const osc = ctx.createOscillator();
    osc.type = 'triangle';
    osc.frequency.value = freq + rand(-30, 30);

    const gain = ctx.createGain();
    const volume = (0.018 + level * 0.05) * (1 - index * 0.15);
    gain.gain.setValueAtTime(volume, start);
    gain.gain.exponentialRampToValueAtTime(0.001, start + 0.035 + level * 0.04);

    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(start);
    osc.stop(start + 0.08);
  });

  // 重击桌面时补一点低频“咚”
  if (surface === 'ground' && level > 0.25) {
    const osc = ctx.createOscillator();
    osc.type = 'sine';
    osc.frequency.value = 160 + rand(-20, 20);

    const gain = ctx.createGain();
    gain.gain.setValueAtTime(0.02 + level * 0.08, start);
    gain.gain.exponentialRampToValueAtTime(0.001, start + 0.09);

    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(start);
    osc.stop(start + 0.1);
  }
}

function handleDiceCollide(event) {
  let impact = 0;
  if (
    event.contact &&
    typeof event.contact.getImpactVelocityAlongNormal === 'function'
  ) {
    impact = Math.abs(event.contact.getImpactVelocityAlongNormal());
  }
  if (impact < 0.6) return;

  let surface = 'dice';
  const otherMaterial = event.body && event.body.material;
  if (otherMaterial === wallMaterial) surface = 'wall';
  else if (otherMaterial === groundMaterial) surface = 'ground';

  playHit(Math.min(1, impact / 8), surface);
}

let currentSkin = 'texture';
const playerSkins = ['texture', 'texture', 'texture', 'texture'];
const playerLastResults = [null, null, null, null];
let rollSkin = 'texture';
const seatDefs = [
  { left: '30%', top: 'calc(100% - 120px)', width: '360px', height: '220px', rotate: '0deg' },
  { left: '70%', top: 'calc(100% - 120px)', width: '360px', height: '220px', rotate: '0deg' },
  { left: 'calc(100% - 120px)', top: '30%', width: '220px', height: '360px', rotate: '-90deg' },
  { left: 'calc(100% - 120px)', top: '70%', width: '220px', height: '360px', rotate: '-90deg' },
  { left: '30%', top: '120px', width: '360px', height: '220px', rotate: '180deg' },
  { left: '70%', top: '120px', width: '360px', height: '220px', rotate: '180deg' },
  { left: '120px', top: '30%', width: '220px', height: '360px', rotate: '90deg' },
  { left: '120px', top: '70%', width: '220px', height: '360px', rotate: '90deg' },
];
const seats = new Array(8).fill(null);
const seatEls = [];
const players = [];
const queue = [];
let turnPlayerId = null;
let rollingPlayerId = null;
let nextPlayerNumber = 1;
let skinMenuOpenPlayerId = null;
const maps = [];
let mapCounter = 1;
let selectedMapId = null;
let activeMapDrag = null;
let throwPower = 1;
let diceScale = 1;
let glassOpacity = 0.45;
let glassRoughness = 0.08;
let glassTransmission = 0.55;
let glassColor = '#9fd8ff';

function createVisual(faces, geometry, faceGroups, orderIndex, role) {
  if (faces === 4 && rollSkin === 'texture') {
    return createD4TexturedVisual(geometry);
  }

  if (faces === 4 && rollSkin === 'image') {
    return createD4ImageVisual(geometry);
  }

  if (rollSkin === 'glass') {
    return createGlassVisual(faces, geometry, faceGroups, role);
  }

  if (rollSkin === 'texture') {
    return createTexturedVisual(faces, geometry, faceGroups, role);
  }

  if (rollSkin === 'image' && role !== 'tens' && role !== 'ones') {
    return createImageVisual(faces, geometry, faceGroups, role);
  }

  if (rollSkin === 'image') {
    return createTexturedVisual(faces, geometry, faceGroups, role);
  }

  let color;
  if (role === 'tens') {
    color = 0xf6c453;
  } else if (role === 'ones') {
    color = 0x74c0fc;
  } else {
    color = palette[orderIndex % palette.length];
  }

  const material = new THREE.MeshStandardMaterial({
    color,
    roughness: 0.35,
    metalness: 0.05,
  });
  const mesh = new THREE.Mesh(geometry, material);
  scene.add(mesh);
  return mesh;
}

function makeNumberTexture(label, bgColor, textColor) {
  const size = 256;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;

  const ctx = canvas.getContext('2d');
  ctx.fillStyle = bgColor;
  ctx.fillRect(0, 0, size, size);
  ctx.strokeStyle = 'rgba(0, 0, 0, 0.18)';
  ctx.lineWidth = 8;
  ctx.strokeRect(4, 4, size - 8, size - 8);
  ctx.fillStyle = textColor;
  const fontSize =
    label.length > 1 ? Math.round(size * 0.3) : Math.round(size * 0.38);
  ctx.font = `bold ${fontSize}px system-ui, sans-serif`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(label, size / 2, size / 2 + size * 0.02);

  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

function mapTrianglesToGroups(geometry, faceGroups) {
  const pos = geometry.attributes.position;
  const index = geometry.index;
  const triangleCount = index ? index.count / 3 : pos.count / 3;
  const mapping = new Array(triangleCount);

  for (let t = 0; t < triangleCount; t++) {
    const a = index ? index.getX(t * 3) : t * 3;
    const b = index ? index.getX(t * 3 + 1) : t * 3 + 1;
    const c = index ? index.getX(t * 3 + 2) : t * 3 + 2;

    const va = new THREE.Vector3(pos.getX(a), pos.getY(a), pos.getZ(a));
    const vb = new THREE.Vector3(pos.getX(b), pos.getY(b), pos.getZ(b));
    const vc = new THREE.Vector3(pos.getX(c), pos.getY(c), pos.getZ(c));
    const normal = new THREE.Vector3()
      .subVectors(vb, va)
      .cross(new THREE.Vector3().subVectors(vc, va))
      .normalize();

    let groupIndex = 0;
    let bestDot = -Infinity;
    for (let g = 0; g < faceGroups.length; g++) {
      const dot = normal.dot(faceGroups[g].normal);
      if (dot > bestDot) {
        bestDot = dot;
        groupIndex = g;
      }
    }
    mapping[t] = groupIndex;
  }

  return mapping;
}

function buildNumberedGeometry(geometry, faceGroups) {
  const triangleGroup = mapTrianglesToGroups(geometry, faceGroups);
  const pos = geometry.attributes.position;
  const index = geometry.index;
  const triangleCount = triangleGroup.length;
  const positions = [];
  const uvs = [];
  const groups = [];

  for (let g = 0; g < faceGroups.length; g++) {
    const normal = faceGroups[g].normal;
    const upRef =
      Math.abs(normal.y) < 0.99
        ? new THREE.Vector3(0, 1, 0)
        : new THREE.Vector3(0, 0, 1);
    const tangent = new THREE.Vector3()
      .crossVectors(upRef, normal)
      .normalize();
    const bitangent = new THREE.Vector3()
      .crossVectors(normal, tangent)
      .normalize();

    const projected = [];
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;

    for (let t = 0; t < triangleCount; t++) {
      if (triangleGroup[t] !== g) continue;
      for (let k = 0; k < 3; k++) {
        const vi = index ? index.getX(t * 3 + k) : t * 3 + k;
        const point = new THREE.Vector3(
          pos.getX(vi),
          pos.getY(vi),
          pos.getZ(vi)
        );
        const x = point.dot(tangent);
        const y = point.dot(bitangent);
        projected.push({ point, x, y });
        minX = Math.min(minX, x);
        minY = Math.min(minY, y);
        maxX = Math.max(maxX, x);
        maxY = Math.max(maxY, y);
      }
    }

    const rangeX = maxX - minX || 1;
    const rangeY = maxY - minY || 1;
    const margin = 0.08;
    const start = positions.length / 3;

    for (const item of projected) {
      positions.push(item.point.x, item.point.y, item.point.z);
      const u = margin + (1 - margin * 2) * ((item.x - minX) / rangeX);
      const v = margin + (1 - margin * 2) * ((item.y - minY) / rangeY);
      uvs.push(u, v);
    }

    const count = positions.length / 3 - start;
    groups.push({ start, count, materialIndex: g });
  }

  const result = new THREE.BufferGeometry();
  result.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  result.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2));
  for (const group of groups) {
    result.addGroup(group.start, group.count, group.materialIndex);
  }
  result.computeVertexNormals();
  return result;
}

function getFaceLabel(faces, role, faceValue) {
  if (faces === 10 && role === 'tens') {
    const tens = (faceValue % 10) * 10;
    return tens === 0 ? '00' : String(tens);
  }
  if (faces === 10 && role === 'ones') {
    return String(faceValue % 10);
  }
  return String(faceValue);
}

function createTexturedVisual(faces, geometry, faceGroups, role) {
  const numberedGeometry = buildNumberedGeometry(geometry, faceGroups);

  let bgColor = '#f5f2ea';
  let textColor = '#1f1f1f';
  if (role === 'tens') bgColor = '#f6c453';
  if (role === 'ones') bgColor = '#74c0fc';

  const materials = faceGroups.map((face) => {
    const label = getFaceLabel(faces, role, face.value);

    return new THREE.MeshStandardMaterial({
      map: makeNumberTexture(label, bgColor, textColor),
      roughness: 0.4,
      metalness: 0.05,
    });
  });

  const mesh = new THREE.Mesh(numberedGeometry, materials);
  scene.add(mesh);
  return mesh;
}

function makeGlassMaterial(map) {
  return new THREE.MeshPhysicalMaterial({
    map,
    transparent: true,
    opacity: glassOpacity,
    roughness: glassRoughness,
    metalness: 0.05,
    clearcoat: 1,
    clearcoatRoughness: 0.08,
    transmission: glassTransmission,
    thickness: 0.5,
    ior: 1.5,
    color: new THREE.Color(glassColor),
    depthWrite: false,
  });
}

function createGlassVisual(faces, geometry, faceGroups, role) {
  if (faces === 4) {
    const visual = new THREE.Group();
    const body = new THREE.Mesh(geometry, makeGlassMaterial(null));
    visual.add(body);

    const vertices = uniqueVertices(geometry);
    vertices.forEach((vertex, index) => {
      const sprite = new THREE.Sprite(
        new THREE.SpriteMaterial({
          map: makeD4SpriteTexture(index + 1),
          transparent: true,
          depthTest: false,
        })
      );
      sprite.position.copy(vertex);
      sprite.scale.setScalar(0.34 * diceScale);
      visual.add(sprite);
    });

    scene.add(visual);
    return visual;
  }

  const numberedGeometry = buildNumberedGeometry(geometry, faceGroups);
  const materials = faceGroups.map((face) => {
    const label = getFaceLabel(faces, role, face.value);
    const map = makeNumberTexture(label, 'rgba(255, 255, 255, 0.12)', '#ffffff');
    return makeGlassMaterial(map);
  });

  const mesh = new THREE.Mesh(numberedGeometry, materials);
  scene.add(mesh);
  return mesh;
}

function createImageVisual(faces, geometry, faceGroups, role) {
  const numberedGeometry = buildNumberedGeometry(geometry, faceGroups);

  let bgColor = '#f5f2ea';
  let textColor = '#1f1f1f';
  if (role === 'tens') bgColor = '#f6c453';
  if (role === 'ones') bgColor = '#74c0fc';

  const materials = faceGroups.map((face) => {
    const fallback = makeNumberTexture(
      getFaceLabel(faces, role, face.value),
      bgColor,
      textColor
    );
    const material = new THREE.MeshStandardMaterial({
      map: fallback,
      roughness: 0.4,
      metalness: 0.05,
    });

    loadFaceImage(material, faces, face.value);

    return material;
  });

  const mesh = new THREE.Mesh(numberedGeometry, materials);
  scene.add(mesh);
  return mesh;
}

function loadFaceImage(material, faces, value) {
  const candidates = [
    `/textures/d${faces}-${value}.png`,
    `/textures/d${faces}-${value}.jpg`,
  ];
  let attempt = 0;

  const tryLoad = () => {
    if (attempt >= candidates.length) return;
    const url = candidates[attempt];
    attempt += 1;

    textureLoader.load(
      url,
      (texture) => {
        texture.colorSpace = THREE.SRGBColorSpace;
        material.map = texture;
        material.needsUpdate = true;
      },
      undefined,
      tryLoad
    );
  };

  tryLoad();
}

function closestVertexIndex(point, vertices) {
  let bestIndex = 0;
  let bestDistance = Infinity;

  for (let i = 0; i < vertices.length; i++) {
    const distance = point.distanceToSquared(vertices[i]);
    if (distance < bestDistance) {
      bestDistance = distance;
      bestIndex = i;
    }
  }

  return bestIndex;
}

function buildD4Geometry(geometry, vertices) {
  const pos = geometry.attributes.position;
  const index = geometry.index;
  const triangleCount = index ? index.count / 3 : pos.count / 3;
  const positions = [];
  const uvs = [];
  const groups = [];
  const faceData = [];

  for (let t = 0; t < triangleCount; t++) {
    const ia = index ? index.getX(t * 3) : t * 3;
    const ib = index ? index.getX(t * 3 + 1) : t * 3 + 1;
    const ic = index ? index.getX(t * 3 + 2) : t * 3 + 2;
    const a = new THREE.Vector3(pos.getX(ia), pos.getY(ia), pos.getZ(ia));
    const b = new THREE.Vector3(pos.getX(ib), pos.getY(ib), pos.getZ(ib));
    const c = new THREE.Vector3(pos.getX(ic), pos.getY(ic), pos.getZ(ic));

    const normal = new THREE.Vector3()
      .subVectors(b, a)
      .cross(new THREE.Vector3().subVectors(c, a))
      .normalize();
    const upRef =
      Math.abs(normal.y) < 0.99
        ? new THREE.Vector3(0, 1, 0)
        : new THREE.Vector3(0, 0, 1);
    const tangent = new THREE.Vector3()
      .crossVectors(upRef, normal)
      .normalize();
    const bitangent = new THREE.Vector3()
      .crossVectors(normal, tangent)
      .normalize();

    const rawPoints = [a, b, c].map((point) => ({
      point,
      x: point.dot(tangent),
      y: point.dot(bitangent),
      value: closestVertexIndex(point, vertices) + 1,
    }));

    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const item of rawPoints) {
      minX = Math.min(minX, item.x);
      minY = Math.min(minY, item.y);
      maxX = Math.max(maxX, item.x);
      maxY = Math.max(maxY, item.y);
    }

    const rangeX = maxX - minX || 1;
    const rangeY = maxY - minY || 1;
    const margin = 0.2;
    const start = positions.length / 3;
    const vertexUVs = rawPoints.map((item) => {
      const u = margin + (1 - margin * 2) * ((item.x - minX) / rangeX);
      const v = margin + (1 - margin * 2) * ((item.y - minY) / rangeY);
      return { u, v, value: item.value };
    });

    const centroidU = (vertexUVs[0].u + vertexUVs[1].u + vertexUVs[2].u) / 3;
    const centroidV = (vertexUVs[0].v + vertexUVs[1].v + vertexUVs[2].v) / 3;
    const inward = 0.22;
    const facePoints = vertexUVs.map((item) => ({
      u: item.u + (centroidU - item.u) * inward,
      v: item.v + (centroidV - item.v) * inward,
      value: item.value,
    }));

    for (let i = 0; i < rawPoints.length; i++) {
      positions.push(rawPoints[i].point.x, rawPoints[i].point.y, rawPoints[i].point.z);
      uvs.push(vertexUVs[i].u, vertexUVs[i].v);
    }
    const count = positions.length / 3 - start;
    groups.push({ start, count, materialIndex: t });
    faceData.push({ points: facePoints });
  }

  const result = new THREE.BufferGeometry();
  result.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  result.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2));
  for (const group of groups) {
    result.addGroup(group.start, group.count, group.materialIndex);
  }
  result.computeVertexNormals();
  return { geometry: result, faceData };
}

function makeD4FaceTexture(points, bgColor, textColor) {
  const size = 512;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');

  ctx.fillStyle = bgColor;
  ctx.fillRect(0, 0, size, size);

  ctx.fillStyle = textColor;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  for (const item of points) {
    const cx = item.u * size;
    const cy = item.v * size;
    ctx.font = `bold ${Math.round(size * 0.12)}px system-ui, sans-serif`;
    ctx.fillText(String(item.value), cx, cy);
  }

  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

function makeD4SpriteTexture(value) {
  const size = 128;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');

  ctx.clearRect(0, 0, size, size);
  ctx.beginPath();
  ctx.arc(size / 2, size / 2, size * 0.42, 0, Math.PI * 2);
  ctx.fillStyle = '#1f1f1f';
  ctx.fill();

  ctx.fillStyle = '#ffffff';
  ctx.font = `bold ${Math.round(size * 0.62)}px system-ui, sans-serif`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(String(value), size / 2, size / 2 + 1);

  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

function createD4TexturedVisual(geometry) {
  const visual = new THREE.Group();
  const body = new THREE.Mesh(
    geometry,
    new THREE.MeshStandardMaterial({
      color: 0xf5f2ea,
      roughness: 0.45,
      metalness: 0.05,
    })
  );
  visual.add(body);

  const vertices = uniqueVertices(geometry);
  vertices.forEach((vertex, index) => {
    const sprite = new THREE.Sprite(
      new THREE.SpriteMaterial({
        map: makeD4SpriteTexture(index + 1),
        transparent: true,
      })
    );
    sprite.position.copy(vertex);
    sprite.scale.setScalar(0.36);
    visual.add(sprite);
  });

  scene.add(visual);
  return visual;
}

function createD4ImageVisual(geometry) {
  const vertices = uniqueVertices(geometry);
  const { geometry: d4Geometry, faceData } = buildD4Geometry(geometry, vertices);

  const materials = faceData.map((face) => {
    const values = face.points.map((point) => point.value);
    const missing = 10 - values.reduce((sum, value) => sum + value, 0);
    const fallback = makeNumberTexture(String(missing), '#f5f2ea', '#1f1f1f');
    const material = new THREE.MeshStandardMaterial({
      map: fallback,
      roughness: 0.4,
      metalness: 0.05,
    });

    loadFaceImage(material, 4, missing);
    return material;
  });

  const mesh = new THREE.Mesh(d4Geometry, materials);
  scene.add(mesh);
  return mesh;
}

function updateTrayDisplay() {
  if (tray.length === 0) {
    trayLabel.textContent = '还没有选择骰子';
    return;
  }

  const order = [];
  const counts = new Map();
  for (const kind of tray) {
    if (!counts.has(kind)) {
      counts.set(kind, 0);
      order.push(kind);
    }
    counts.set(kind, counts.get(kind) + 1);
  }

  trayLabel.textContent = order
    .map((kind) => `${counts.get(kind)}${kind}`)
    .join(' + ');
}

function clearDice() {
  for (const die of diceList) {
    scene.remove(die.mesh);
    world.removeBody(die.body);
  }
  diceList = [];
}

const MAX_HOLD_TIME = 1.0;

// 根据滑动方向和按住时长，算出骰子的初速度和旋转速度
function tossFor(fling) {
  if (!fling) {
    return {
      vx: rand(-0.6, 0.6),
      vy: 2.3 + Math.random() * 0.5,
      vz: rand(-0.6, 0.6),
      ax: rand(-6, 6),
      ay: rand(-6, 6),
      az: rand(-6, 6),
    };
  }

  const dx = fling.dx;
  const dy = fling.dy;
  const dist = Math.hypot(dx, dy);
  const power = Math.max(0.15, Math.min(1, dist / 500));

  let dirX;
  let dirZ;
  if (dist < 8) {
    dirX = 0;
    dirZ = -1;
  } else {
    dirX = dx / dist;
    dirZ = dy / dist;
  }

  const speed = (1.0 + 7.2 * power) * throwPower;
  const vx = dirX * speed;
  const vz = dirZ * speed;
  const vy = (1.0 + 3.6 * power) * throwPower;
  const tumble = (2 + 12 * power) * throwPower;

  return {
    vx,
    vy,
    vz,
    ax: -dirZ * tumble * 0.5 + rand(-1, 1),
    ay: dirX * tumble * 0.5 + rand(-1, 1),
    az: rand(-tumble / 2, tumble / 2),
  };
}

function enableShadows(object) {
  object.traverse((child) => {
    if (child.isMesh) {
      child.castShadow = true;
      child.receiveShadow = true;
    }
  });
}

function createDie(faces, role, orderIndex, totalDice, spacing, fling) {
  const geometry = createDiceGeometry(faces, diceScale);
  const faceGroups = buildFaceGroups(geometry);
  const visual = createVisual(faces, geometry, faceGroups, orderIndex, role);
  enableShadows(visual);

  const body = new CANNON.Body({
    mass: 1,
    shape: createPhysicsShape(geometry),
  });
  body.linearDamping = 0.05;
  body.angularDamping = 0.08;

  const x = (orderIndex - (totalDice - 1) / 2) * spacing;
  body.position.set(x, 2.4, rand(-0.2, 0.2));

  const toss = tossFor(fling);
  body.velocity.set(
    toss.vx + rand(-0.12, 0.12),
    toss.vy + rand(-0.1, 0.1),
    toss.vz + rand(-0.12, 0.12)
  );
  body.angularVelocity.set(
    toss.ax + rand(-1, 1),
    toss.ay + rand(-1, 1),
    toss.az + rand(-1, 1)
  );
  world.addBody(body);
  body.addEventListener('collide', handleDiceCollide);

  const die = {
    mesh: visual,
    body,
    faces: faceGroups,
    role,
    faceCount: faces,
  };
  if (faces === 4) {
    die.d4Vertices = uniqueVertices(geometry);
  }
  diceList.push(die);
  return diceList.length - 1;
}

let lastRollWasPush = false;
let lastRollPlayer = 0;
let lastRollLabel = '';
let lastRollKinds = [];

function rollTray(fling = null, options = {}) {
  ensureAudio();
  clearDice();
  hasResult = false;
  settleFrames = 0;
  lastRollWasPush = options.push === true;
  lastRollPlayer = options.playerId ?? currentPlayer;
  rollSkin = options.skin ?? 'texture';
  resultPanel.classList.remove('show');
  hint.textContent = lastRollWasPush ? '孤注一掷：第二次投掷……' : '骰子滚动中……';
  results.textContent = '';

  const kinds =
    options.kinds && options.kinds.length
      ? [...options.kinds]
      : tray.length > 0
        ? [...tray]
        : ['d6'];
  lastRollKinds = kinds;
  lastRollLabel = describeKinds(kinds);
  const specs = kinds.map((kind) => ({ kind }));

  let totalDice = 0;
  for (const spec of specs) {
    totalDice += spec.kind === 'd100' ? 2 : 1;
  }

  const spacing = 0.9;
  let orderIndex = 0;
  resultSlots = [];

  for (const spec of specs) {
    if (spec.kind === 'd100') {
      const tensIndex = createDie(10, 'tens', orderIndex, totalDice, spacing, fling);
      orderIndex += 1;
      const onesIndex = createDie(10, 'ones', orderIndex, totalDice, spacing, fling);
      orderIndex += 1;
      resultSlots.push({ type: 'd100', tensIndex, onesIndex });
    } else {
      const faces = Number(spec.kind.slice(1));
      const dieIndex = createDie(faces, null, orderIndex, totalDice, spacing, fling);
      orderIndex += 1;
      resultSlots.push({ type: 'die', dieIndex });
    }
  }
}

function uniqueVertices(geometry) {
  const pos = geometry.attributes.position;
  const map = new Map();

  for (let i = 0; i < pos.count; i++) {
    const x = pos.getX(i);
    const y = pos.getY(i);
    const z = pos.getZ(i);
    const key = `${x.toFixed(5)},${y.toFixed(5)},${z.toFixed(5)}`;
    if (!map.has(key)) {
      map.set(key, new THREE.Vector3(x, y, z));
    }
  }

  return Array.from(map.values()).sort(
    (a, b) => a.x - b.x || a.y - b.y || a.z - b.z
  );
}

function readDie(die) {
  if (die.faceCount === 4) {
    let bestIndex = 0;
    let bestY = -Infinity;

    die.d4Vertices.forEach((vertex, index) => {
      const world = vertex.clone().applyQuaternion(die.body.quaternion);
      if (world.y > bestY) {
        bestY = world.y;
        bestIndex = index;
      }
    });

    return bestIndex + 1;
  }

  let bestValue = die.faces[0].value;
  let bestDot = -Infinity;

  for (const face of die.faces) {
    const worldNormal = face.normal.clone().applyQuaternion(die.body.quaternion);
    const dot = worldNormal.dot(up);
    if (dot > bestDot) {
      bestDot = dot;
      bestValue = face.value;
    }
  }

  return bestValue;
}

function diceAreSettled() {
  for (const die of diceList) {
    const speed = Math.hypot(
      die.body.velocity.x,
      die.body.velocity.y,
      die.body.velocity.z
    );
    const angularSpeed = Math.hypot(
      die.body.angularVelocity.x,
      die.body.angularVelocity.y,
      die.body.angularVelocity.z
    );
    if (speed > 0.05 || angularSpeed > 0.05) {
      return false;
    }
  }
  return true;
}

function showResults() {
  const parts = [];

  for (const slot of resultSlots) {
    if (slot.type === 'die') {
      parts.push(String(readDie(diceList[slot.dieIndex])));
      continue;
    }

    const tensValue = readDie(diceList[slot.tensIndex]);
    const onesValue = readDie(diceList[slot.onesIndex]);
    const tens = (tensValue % 10) * 10;
    const ones = onesValue % 10;
    let total = tens + ones;
    if (total === 0) {
      total = 100;
    }
    parts.push(String(total));
  }

  const total = parts.reduce((sum, value) => sum + Number(value), 0);
  const player = playerById(lastRollPlayer);
  if (player) {
    player.lastResult = total;
  }

  results.textContent = `结果：${parts.join(' + ')} = ${total}`;
  hint.textContent = '投掷完成';

  resultLabel.textContent = `玩家 ${player ? player.name : lastRollPlayer} · ${
    lastRollWasPush ? '孤注一掷结果' : '本次结果'
  }`;
  resultBig.textContent = String(total);
  resultDetail.textContent = parts.join(' + ');
  addHistory(lastRollLabel, total);

  const seatIndex = seats.indexOf(lastRollPlayer);
  let resultAngle = 0;
  if (seatIndex === 2 || seatIndex === 3) resultAngle = -90;
  else if (seatIndex === 4 || seatIndex === 5) resultAngle = 180;
  else if (seatIndex === 6 || seatIndex === 7) resultAngle = 90;
  document
    .querySelector('#result-card')
    .style.setProperty('--rotate', `${resultAngle}deg`);

  resultPanel.classList.add('show');

  if (rollingPlayerId != null) {
    const queueIndex = queue.indexOf(rollingPlayerId);
    if (queueIndex >= 0) queue.splice(queueIndex, 1);
    rollingPlayerId = null;
    turnPlayerId = null;
    updateQueueLabel();
    advanceQueue();
    renderSeats();
  }
}

// 界面按钮
const pickerButtons = document.querySelectorAll('#picker button');
pickerButtons.forEach((button) => {
  button.addEventListener('click', () => {
    tray.push(button.dataset.kind);
    updateTrayDisplay();
  });
});

document.querySelector('#undo').addEventListener('click', () => {
  tray.pop();
  updateTrayDisplay();
});

document.querySelector('#clear').addEventListener('click', () => {
  tray.length = 0;
  updateTrayDisplay();
});

document.querySelector('#roll').addEventListener('click', () => rollTray(null));

document.querySelector('#confirm').addEventListener('click', () => {
  resultPanel.classList.remove('show');
  if (lastRollPlayer != null) {
    const player = playerById(lastRollPlayer);
    if (player) player.view = 'menu';
    renderSeats();
  }
});

document.querySelector('#push-roll').addEventListener('click', () => {
  resultPanel.classList.remove('show');
  rollTray(null, {
    push: true,
    playerId: lastRollPlayer,
    kinds: [...lastRollKinds],
  });
});

const skinButtons = document.querySelectorAll('#skin-row button');
function setSkin(skin) {
  currentSkin = skin;
  playerSkins[currentPlayer] = skin;
  skinButtons.forEach((button) => {
    button.classList.toggle('active', button.dataset.skin === skin);
  });
}

function syncSkinButtons() {
  skinButtons.forEach((button) => {
    button.classList.toggle('active', button.dataset.skin === currentSkin);
  });
}

skinButtons.forEach((button) => {
  button.addEventListener('click', () => setSkin(button.dataset.skin));
});
setSkin(currentSkin);
syncSkinButtons();

document.documentElement.style.setProperty('--paper1', `url(${paper1Url})`);
document.documentElement.style.setProperty('--paper2', `url(${paper2Url})`);
document.documentElement.style.setProperty('--paper3', `url(${paper3Url})`);
document.documentElement.style.setProperty('--paper4', `url(${paper4Url})`);
document.documentElement.style.setProperty('--paper-stack', `url(${stackPaperUrl})`);

function createSeatElements() {
  const layer = document.querySelector('#seat-layer');
  seatDefs.forEach((def, index) => {
    const el = document.createElement('div');
    el.className = 'seat empty';
    Object.assign(el.style, {
      left: def.left,
      top: def.top,
      right: def.right,
      bottom: def.bottom,
      width: def.width,
      height: def.height,
      transform: `translate(-50%, -50%) rotate(${def.rotate})`,
    });
    el.dataset.baseTransform = `translate(-50%, -50%) rotate(${def.rotate})`;
    el.addEventListener('click', () => onSeatClick(index));
    layer.appendChild(el);
    seatEls.push(el);
  });
}

function playerById(id) {
  return players.find((player) => player.id === id);
}

function renderSeats() {
  seats.forEach((playerId, index) => {
    let el = seatEls[index];
    if (!el) return;
    const player = playerId != null ? playerById(playerId) : null;
    el.classList.toggle('empty', player == null);
    el.classList.toggle('turn', playerId != null && playerId === turnPlayerId);
    el.classList.toggle('menu-paper', player != null && player.view === 'menu');

    if (!player) {
      el.innerHTML = '空位<br>点击坐下';
      return;
    }

    el.innerHTML = '';
    const paperByView = {
      stats: 'var(--paper2)',
      action: 'var(--paper3)',
      request: 'var(--paper4)',
      skin: 'var(--paper4)',
    };
    const front = document.createElement('div');
    front.className = 'paper-front';
    el.append(front);

    const frontPaper =
      player.view === 'menu'
        ? 'var(--paper-stack)'
        : paperByView[player.view] || 'var(--paper1)';
    front.style.backgroundImage = frontPaper;
    el = front;

    const title = document.createElement('div');
    title.className = 'panel-title';
    title.textContent = `玩家 ${player.name}`;
    el.appendChild(title);

    if (player.view === 'stats') {
      const page = document.createElement('div');
      page.className = 'panel-info';
      page.textContent = '力量 / 敏捷 / 意志 …（待填充）';
      el.appendChild(page);

      const backBtn = document.createElement('button');
      backBtn.textContent = '上一页';
      backBtn.addEventListener('click', () => {
        player.view = 'menu';
        renderSeats();
      });
      el.appendChild(backBtn);
      return;
    }

    if (player.view === 'action') {
      const page = document.createElement('div');
      page.className = 'panel-info';
      page.textContent = '行动记录（待填充）';
      el.appendChild(page);

      const backBtn = document.createElement('button');
      backBtn.textContent = '上一页';
      backBtn.addEventListener('click', () => {
        player.view = 'menu';
        renderSeats();
      });
      el.appendChild(backBtn);
      return;
    }

    if (player.view === 'skin') {
      const page = document.createElement('div');
      page.className = 'panel-info';
      page.textContent = '选择骰子外观';
      el.appendChild(page);

      const menu = document.createElement('div');
      menu.className = 'skin-menu';

      const normalBtn = document.createElement('button');
      normalBtn.textContent = '普通骰子';
      normalBtn.addEventListener('click', () => {
        player.skin = 'texture';
        player.view = 'menu';
        renderSeats();
      });

      const glassBtn = document.createElement('button');
      glassBtn.textContent = '玻璃骰子';
      glassBtn.addEventListener('click', () => {
        player.skin = 'glass';
        player.view = 'menu';
        renderSeats();
      });

      menu.append(normalBtn, glassBtn);
      el.appendChild(menu);

      const backBtn = document.createElement('button');
      backBtn.textContent = '上一页';
      backBtn.addEventListener('click', () => {
        player.view = 'menu';
        renderSeats();
      });
      el.appendChild(backBtn);
      return;
    }

    if (player.view === 'request') {
      const page = document.createElement('div');
      page.className = 'panel-info';
      page.textContent = '申请投掷';
      el.appendChild(page);

      const trayLabel = document.createElement('div');
      trayLabel.className = 'panel-info';
      trayLabel.textContent = player.tray.length
        ? `已选：${describeKinds(player.tray)}`
        : '已选：无';
      el.appendChild(trayLabel);

      const picker = document.createElement('div');
      picker.className = 'dice-picker';
      ['d4', 'd6', 'd8', 'd10', 'd12', 'd20', 'd100'].forEach((kind) => {
        const button = document.createElement('button');
        button.textContent = kind;
        button.addEventListener('click', () => {
          player.tray.push(kind);
          renderSeats();
          updateQueueLabel();
        });
        picker.appendChild(button);
      });
      el.appendChild(picker);

      if (playerId === turnPlayerId) {
        const turnHint = document.createElement('div');
        turnHint.className = 'panel-info';
        turnHint.textContent = '轮到你投掷（也可在大桌上滑动）';
        el.appendChild(turnHint);

        const rollBtn = document.createElement('button');
        rollBtn.textContent = '投掷';
        rollBtn.addEventListener('click', () => startTurnRoll(player.id));
        el.appendChild(rollBtn);
      }

      const backBtn = document.createElement('button');
      backBtn.textContent = '上一页';
      backBtn.addEventListener('click', () => {
        player.view = 'menu';
        renderSeats();
      });
      el.appendChild(backBtn);
      return;
    }

    const info = document.createElement('div');
    info.className = 'panel-info';
    info.textContent =
      player.lastResult == null ? '个人信息（待填充）' : `最近结果：${player.lastResult}`;
    el.appendChild(info);

    const actions = document.createElement('div');
    actions.className = 'panel-actions';

    const viewBtn = document.createElement('button');
    viewBtn.textContent = '查看数值';
    viewBtn.addEventListener('click', () => {
      player.view = 'stats';
      renderSeats();
    });

    const actBtn = document.createElement('button');
    actBtn.textContent = '记录行动';
    actBtn.addEventListener('click', () => {
      player.view = 'action';
      renderSeats();
    });

    const reqBtn = document.createElement('button');
    reqBtn.textContent = '申请投掷';
    reqBtn.addEventListener('click', () => {
      requestRoll(player.id);
      player.view = 'request';
      renderSeats();
    });

    const skinBtn = document.createElement('button');
    skinBtn.textContent = '更改皮肤';
    skinBtn.addEventListener('click', () => {
      player.view = 'skin';
      renderSeats();
    });

    const leaveBtn = document.createElement('button');
    leaveBtn.textContent = '离开座位';
    leaveBtn.addEventListener('click', (event) => {
      event.stopPropagation();
      leaveSeat(player.id);
    });

    actions.append(viewBtn, actBtn, reqBtn, skinBtn, leaveBtn);
    el.appendChild(actions);

    if (playerId === turnPlayerId) {
      const turnHint = document.createElement('div');
      turnHint.className = 'panel-info';
      turnHint.textContent = '轮到你投掷（也可在大桌上滑动）';
      el.appendChild(turnHint);

      const rollBtn = document.createElement('button');
      rollBtn.textContent = '投掷';
      rollBtn.addEventListener('click', () => startTurnRoll(player.id));
      el.appendChild(rollBtn);
    }
  });
}

function updateQueueLabel() {
  const label = document.querySelector('#queue-label');
  label.textContent = queue.length
    ? `排队：${queue
        .map((id) => {
          const player = playerById(id);
          const dice = player.tray.length ? describeKinds(player.tray) : '待选';
          return `玩家${player.name}(${dice})`;
        })
        .join(' → ')}`
    : '排队：无';
}

function requestRoll(playerId) {
  if (!queue.includes(playerId)) queue.push(playerId);
  updateQueueLabel();
  advanceQueue();
  renderSeats();
}

function advanceQueue() {
  if (rollingPlayerId != null) return;
  if (turnPlayerId == null && queue.length > 0) {
    turnPlayerId = queue[0];
    updateQueueLabel();
    renderSeats();
  }
}

function cycleSkin(playerId) {
  const player = playerById(playerId);
  if (!player) return;
  player.skin = player.skin === 'glass' ? 'texture' : 'glass';
  renderSeats();
}

function leaveSeat(playerId) {
  const seatIndex = seats.indexOf(playerId);
  if (seatIndex >= 0) seats[seatIndex] = null;

  const queueIndex = queue.indexOf(playerId);
  if (queueIndex >= 0) queue.splice(queueIndex, 1);

  if (turnPlayerId === playerId) turnPlayerId = null;
  if (rollingPlayerId === playerId) rollingPlayerId = null;

  updateQueueLabel();
  advanceQueue();
  renderSeats();
}

function startTurnRoll(playerId, fling = null) {
  const player = playerById(playerId);
  if (!player || player.tray.length === 0) {
    alert('请先选择骰子');
    return;
  }
  rollingPlayerId = playerId;
  rollTray(fling, {
    playerId,
    kinds: [...player.tray],
    skin: player.skin,
  });
  player.tray = [];
  renderSeats();
}

function onSeatClick(index) {
  if (seats[index] != null) return;
  if (seats.filter((seat) => seat != null).length >= 8) {
    alert('最多 8 名玩家');
    return;
  }

  const playerId = nextPlayerNumber;
  nextPlayerNumber += 1;
  players.push({
    id: playerId,
    name: playerId,
    skin: 'texture',
    lastResult: null,
    tray: [],
    view: 'menu',
  });
  seats[index] = playerId;
  renderSeats();
}

function initSeats() {
  createSeatElements();
  const first = {
    id: 1,
    name: 1,
    skin: 'texture',
    lastResult: null,
    tray: [],
    view: 'menu',
  };
  players.push(first);
  seats[0] = 1;
  nextPlayerNumber = 2;
  renderSeats();
  updateQueueLabel();
}

initSeats();

function makeMapTexture(name, color) {
  const size = 1024;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = color;
  ctx.fillRect(0, 0, size, size);
  ctx.fillStyle = 'rgba(255, 255, 255, 0.9)';
  ctx.font = 'bold 72px system-ui, sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(name, size / 2, size / 2);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

function createMap(name, x, z) {
  const colors = ['#3f5f6a', '#5a4a6a', '#6a5a3f'];
  const geometry = new THREE.PlaneGeometry(3.2, 2.4);
  const material = new THREE.MeshStandardMaterial({
    map: makeMapTexture(name, colors[(mapCounter - 1) % colors.length]),
    roughness: 0.8,
    metalness: 0.05,
    transparent: true,
    opacity: 0.86,
  });
  const mesh = new THREE.Mesh(geometry, material);
  mesh.rotation.x = -Math.PI / 2;
  mesh.position.set(x, 0.02, z);
  mesh.userData.mapId = mapCounter;
  scene.add(mesh);

  const map = { id: mapCounter, name, mesh, scale: 1 };
  maps.push(map);
  mapCounter += 1;
  updateMapRenderOrder();
  return map;
}

function updateMapRenderOrder() {
  maps.forEach((map, index) => {
    map.mesh.renderOrder = index + 1;
  });
}

function bringMapToFront(mapId) {
  const index = maps.findIndex((map) => map.id === mapId);
  if (index < 0) return;
  const [map] = maps.splice(index, 1);
  maps.push(map);
  updateMapRenderOrder();
}

function deleteMap(mapId) {
  const index = maps.findIndex((map) => map.id === mapId);
  if (index < 0) return;
  const map = maps[index];
  scene.remove(map.mesh);
  maps.splice(index, 1);
  if (selectedMapId === mapId) {
    selectedMapId = null;
    document.querySelector('#map-menu').classList.add('hidden');
  }
  updateMapRenderOrder();
}

function showMapMenu(map) {
  selectedMapId = map.id;
  document.querySelector('#map-menu').classList.remove('hidden');
  updateMapMenuPosition();
}

function hideMapMenu() {
  selectedMapId = null;
  document.querySelector('#map-menu').classList.add('hidden');
}

function updateMapMenuPosition() {
  if (selectedMapId == null) return;
  const map = maps.find((item) => item.id === selectedMapId);
  if (!map) {
    hideMapMenu();
    return;
  }
  const projected = map.mesh.position.clone();
  projected.y += 1.2;
  projected.project(camera);
  const x = (projected.x * 0.5 + 0.5) * window.innerWidth;
  const y = (-projected.y * 0.5 + 0.5) * window.innerHeight;
  const menu = document.querySelector('#map-menu');
  menu.style.left = `${x}px`;
  menu.style.top = `${y}px`;
}

function raycastMap(event) {
  const rect = renderer.domElement.getBoundingClientRect();
  const ndc = new THREE.Vector2(
    ((event.clientX - rect.left) / rect.width) * 2 - 1,
    -((event.clientY - rect.top) / rect.height) * 2 + 1
  );
  const raycaster = new THREE.Raycaster();
  raycaster.setFromCamera(ndc, camera);
  const hits = raycaster.intersectObjects(
    maps.map((map) => map.mesh),
    false
  );
  if (!hits.length) return null;
  return maps.find((map) => map.mesh === hits[0].object) || null;
}

function pointOnTable(event) {
  const rect = renderer.domElement.getBoundingClientRect();
  const ndc = new THREE.Vector2(
    ((event.clientX - rect.left) / rect.width) * 2 - 1,
    -((event.clientY - rect.top) / rect.height) * 2 + 1
  );
  const raycaster = new THREE.Raycaster();
  raycaster.setFromCamera(ndc, camera);
  const plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
  const point = new THREE.Vector3();
  return raycaster.ray.intersectPlane(plane, point) ? point : null;
}

function initMaps() {
  createMap('地图 1', -1.5, 0);
  createMap('地图 2', 1.5, 0.5);
}

document.querySelector('#map-add').addEventListener('click', () => {
  const map = createMap(`地图 ${mapCounter}`, 0, 0);
  bringMapToFront(map.id);
  showMapMenu(map);
});

document.querySelector('#map-top').addEventListener('click', () => {
  if (selectedMapId != null) bringMapToFront(selectedMapId);
});

document.querySelector('#map-delete').addEventListener('click', () => {
  if (selectedMapId != null) deleteMap(selectedMapId);
});

initMaps();

// 鼠标和手指的滑动投掷
let swipeStart = null;
const canvas = renderer.domElement;

canvas.addEventListener('pointerdown', (event) => {
  const hitMap = raycastMap(event);
  if (hitMap) {
    bringMapToFront(hitMap.id);
    showMapMenu(hitMap);
    const point = pointOnTable(event);
    if (point) {
      activeMapDrag = {
        mapId: hitMap.id,
        offsetX: hitMap.mesh.position.x - point.x,
        offsetZ: hitMap.mesh.position.z - point.z,
      };
    }
    if (event.pointerId !== undefined) {
      canvas.setPointerCapture(event.pointerId);
    }
    return;
  }

  hideMapMenu();
  swipeStart = { x: event.clientX, y: event.clientY, t: performance.now() };
  if (event.pointerId !== undefined) {
    canvas.setPointerCapture(event.pointerId);
  }
});

canvas.addEventListener('pointermove', (event) => {
  if (!activeMapDrag) return;
  const map = maps.find((item) => item.id === activeMapDrag.mapId);
  const point = pointOnTable(event);
  if (!map || !point) return;

  const halfW = 2 * map.scale;
  const halfD = 1.5 * map.scale;
  const nx = point.x + activeMapDrag.offsetX;
  const nz = point.z + activeMapDrag.offsetZ;
  map.mesh.position.x = Math.max(
    -TRAY_HALF + halfW,
    Math.min(TRAY_HALF - halfW, nx)
  );
  map.mesh.position.z = Math.max(
    -TRAY_HALF + halfD,
    Math.min(TRAY_HALF - halfD, nz)
  );
  updateMapMenuPosition();
});

canvas.addEventListener('pointerup', (event) => {
  if (activeMapDrag) {
    activeMapDrag = null;
    updateMapMenuPosition();
    return;
  }

  if (swipeStart && turnPlayerId != null && rollingPlayerId == null) {
    const dx = event.clientX - swipeStart.x;
    const dy = event.clientY - swipeStart.y;
    const holdTime = Math.max((performance.now() - swipeStart.t) / 1000, 0.02);
    startTurnRoll(turnPlayerId, { dx, dy, holdTime });
  }
  swipeStart = null;
});

let zoomFactor = 1;
canvas.addEventListener(
  'wheel',
  (event) => {
    event.preventDefault();
    const hitMap = raycastMap(event);
    if (hitMap) {
      hitMap.scale = Math.max(
        0.35,
        Math.min(3, hitMap.scale * (event.deltaY > 0 ? 0.9 : 1.1))
      );
      hitMap.mesh.scale.setScalar(hitMap.scale);
      showMapMenu(hitMap);
      updateMapMenuPosition();
      return;
    }

    zoomFactor *= 1 + event.deltaY * 0.001;
    zoomFactor = Math.max(0.45, Math.min(2.5, zoomFactor));
    camera.position.set(0, 8 * zoomFactor, 16 * zoomFactor);
    camera.lookAt(0, 0, 0);
  },
  { passive: false }
);

// 动画循环
let lastTime = performance.now();

function animate() {
  const now = performance.now();
  const delta = Math.min((now - lastTime) / 1000, 0.05);
  lastTime = now;

  world.step(1 / 60, delta, 3);

  for (const die of diceList) {
    die.mesh.position.copy(die.body.position);
    die.mesh.quaternion.copy(die.body.quaternion);
  }

  if (!hasResult && diceList.length > 0) {
    if (diceAreSettled()) {
      settleFrames += 1;
    } else {
      settleFrames = 0;
    }
    if (settleFrames > 30) {
      hasResult = true;
      showResults();
    }
  }

  updateMapMenuPosition();
  renderer.render(scene, camera);
  requestAnimationFrame(animate);
}

animate();

window.addEventListener('resize', () => {
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(window.innerWidth, window.innerHeight);
});
