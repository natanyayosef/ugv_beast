/**
 * Scene data from ugv_autonomy_node (through /api/autonomy/scene/*), shared by the 2D map canvas and
 * the three.js view. Nothing is rendered on the robot any more: it sends
 *   layers.json  - cleaned 2D map as vector polygons (walls, furniture) + frontiers + versions
 *   raster.png   - the cleaned map as classes (0 unknown, 128 free, 192 furniture, 255 wall)
 *   floor.png    - top-down floor colours seen by the depth camera (RGBA)
 *   blocks.bin   - surface meshes per 8x8x8 voxel block, only the blocks changed since the last call
 *
 * One SceneSource exists per (live | saved map id); it polls only while someone is subscribed.
 */

export interface Polygon {
  outer: Array<[number, number]>;
  holes: Array<Array<[number, number]>>;
}

export interface SceneLayers {
  resolution: number;
  origin_x: number;
  origin_y: number;
  width: number;
  height: number;
  walls: Polygon[];
  furniture: Polygon[];
  frontiers: Array<[number, number]>;
  manhattan_deg: number | null;
  wall_height: number;
}

export interface FloorMeta {
  origin_x: number;
  origin_y: number;
  cell: number;
  width: number;
  height: number;
}

export interface MeshBlock {
  key: string;
  version: number;
  positions: Float32Array;
  normals: Int8Array;
  colors: Uint8Array;
  indices: Uint16Array;
}

export interface SceneSnapshot {
  source: 'live' | 'saved' | null;
  layers: SceneLayers | null;
  layersVersion: string | null;
  raster: ImageBitmap | HTMLImageElement | null;
  floor: ImageBitmap | HTMLImageElement | null;
  floorMeta: FloorMeta | null;
  epoch: number;
  meshVersion: number;
  refined: boolean;
  error: string | null;
}

export interface BlockUpdate {
  reset: boolean;
  changed: MeshBlock[];
  removed: string[];
}

type Listener = () => void;
type BlockListener = (u: BlockUpdate) => void;

// ------------------------------------------------------------------------------------------------
// UGS1 parser (see scene3d.py): little endian, every section padded to 4 bytes
// ------------------------------------------------------------------------------------------------
export function parseBlocks(buf: ArrayBuffer): { epoch: number; version: number; blocks: Array<MeshBlock | { key: string; version: number; removed: true }> } {
  const dv = new DataView(buf);
  const magic = String.fromCharCode(dv.getUint8(0), dv.getUint8(1), dv.getUint8(2), dv.getUint8(3));
  if (magic !== 'UGS1') throw new Error('bad scene blob');
  const epoch = dv.getUint32(4, true);
  const version = dv.getUint32(8, true);
  const count = dv.getUint32(12, true);
  let off = 20;
  const pad4 = (n: number) => (n + 3) & ~3;
  const blocks: Array<MeshBlock | { key: string; version: number; removed: true }> = [];
  for (let i = 0; i < count; i++) {
    const bx = dv.getInt32(off, true);
    const by = dv.getInt32(off + 4, true);
    const bz = dv.getInt32(off + 8, true);
    const ver = dv.getUint32(off + 12, true);
    const nv = dv.getUint32(off + 16, true);
    const ni = dv.getUint32(off + 20, true);
    off += 24;
    const key = `${bx},${by},${bz}`;
    if (!nv) {
      blocks.push({ key, version: ver, removed: true });
      continue;
    }
    // copies: the views must stay valid (and aligned) after the response buffer is dropped
    const positions = new Float32Array(buf.slice(off, off + nv * 12));
    off += nv * 12;
    const normals = new Int8Array(buf.slice(off, off + nv * 3));
    off += pad4(nv * 3);
    const colors = new Uint8Array(buf.slice(off, off + nv * 3));
    off += pad4(nv * 3);
    const indices = new Uint16Array(buf.slice(off, off + ni * 2));
    off += pad4(ni * 2);
    blocks.push({ key, version: ver, positions, normals, colors, indices });
  }
  return { epoch, version, blocks };
}

async function loadImage(url: string): Promise<ImageBitmap | HTMLImageElement | null> {
  const res = await fetch(url, { cache: 'no-store' });
  if (!res.ok) return null;
  const blob = await res.blob();
  if (typeof createImageBitmap === 'function') {
    try {
      return await createImageBitmap(blob);
    } catch {
      /* fall through */
    }
  }
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = URL.createObjectURL(blob);
  });
}

const LAYERS_MS = 1500;
const BLOCKS_MS = 1500;

class SceneSource {
  readonly mapId: string | null;
  snap: SceneSnapshot = {
    source: null,
    layers: null,
    layersVersion: null,
    raster: null,
    floor: null,
    floorMeta: null,
    epoch: 0,
    meshVersion: 0,
    refined: false,
    error: null,
  };
  /** Every block currently known, for late subscribers (the 3D view mounts after the 2D map) */
  blocks = new Map<string, MeshBlock>();
  private listeners = new Set<Listener>();
  private blockListeners = new Set<BlockListener>();
  private floorVersion: string | null = null;
  private timers: number[] = [];
  private running = false;
  private wantBlocks = 0;

  constructor(mapId: string | null) {
    this.mapId = mapId;
  }

  private q(extra: Record<string, string | number | null | undefined> = {}) {
    const p = new URLSearchParams();
    if (this.mapId) p.set('map', this.mapId);
    for (const [k, v] of Object.entries(extra)) if (v !== null && v !== undefined && v !== '') p.set(k, String(v));
    const s = p.toString();
    return s ? `?${s}` : '';
  }

  subscribe(l: Listener): () => void {
    this.listeners.add(l);
    this.start();
    return () => {
      this.listeners.delete(l);
      this.maybeStop();
    };
  }

  subscribeBlocks(l: BlockListener): () => void {
    this.blockListeners.add(l);
    this.wantBlocks++;
    // replay what we already have
    if (this.blocks.size) l({ reset: true, changed: Array.from(this.blocks.values()), removed: [] });
    this.start();
    if (this.wantBlocks === 1) this.loopBlocks();
    return () => {
      this.blockListeners.delete(l);
      this.wantBlocks--;
      this.maybeStop();
    };
  }

  private emit() {
    this.snap = { ...this.snap };
    this.listeners.forEach((l) => l());
  }

  private start() {
    if (this.running) return;
    this.running = true;
    this.loopLayers();
  }

  private maybeStop() {
    if (this.listeners.size === 0 && this.blockListeners.size === 0) {
      this.running = false;
      this.timers.forEach((t) => window.clearTimeout(t));
      this.timers = [];
    }
  }

  private later(fn: () => void, ms: number) {
    this.timers.push(window.setTimeout(fn, ms));
    if (this.timers.length > 16) this.timers = this.timers.slice(-8);
  }

  private async loopLayers() {
    if (!this.running) return;
    if (document.visibilityState !== 'hidden') {
      try {
        await this.pollLayers();
        if (this.snap.error) this.snap.error = null;
      } catch (e) {
        this.snap.error = e instanceof Error ? e.message : String(e);
        this.emit();
      }
    }
    // a saved map changes only when the background refine finishes
    this.later(() => this.loopLayers(), this.snap.source === 'saved' ? 4000 : LAYERS_MS);
  }

  private async pollLayers() {
    const res = await fetch(`/api/autonomy/scene/layers.json${this.q({ since: this.snap.layersVersion })}`, { cache: 'no-store' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const j = await res.json();
    let changed = false;
    if (j.source !== this.snap.source) {
      this.snap.source = j.source;
      changed = true;
    }
    if (j.scene) {
      if (j.scene.epoch !== this.snap.epoch || j.scene.version !== this.snap.meshVersion || j.scene.refined !== this.snap.refined) {
        this.snap.refined = !!j.scene.refined;
        changed = true;
      }
    }
    if (!j.unchanged) {
      this.snap.layers = j.layers ?? null;
      this.snap.layersVersion = j.version;
      this.snap.raster = j.layers ? await loadImage(`/api/autonomy/scene/raster.png${this.q({ v: j.version })}`) : null;
      changed = true;
    }
    if (j.floor_version !== this.floorVersion) {
      this.floorVersion = j.floor_version;
      this.snap.floor = j.floor_version ? await loadImage(`/api/autonomy/scene/floor.png${this.q({ v: j.floor_version })}`) : null;
      this.snap.floorMeta = j.floor_version ? j.floor ?? null : null;
      changed = true;
    }
    if (changed) this.emit();
  }

  private async loopBlocks() {
    if (!this.running || this.wantBlocks <= 0) return;
    if (document.visibilityState !== 'hidden') {
      try {
        await this.pollBlocks();
      } catch {
        /* next round */
      }
    }
    if (this.wantBlocks > 0) this.later(() => this.loopBlocks(), this.snap.source === 'saved' ? 4000 : BLOCKS_MS);
  }

  private async pollBlocks() {
    const res = await fetch(
      `/api/autonomy/scene/blocks.bin${this.q({ since: this.snap.meshVersion, epoch: this.snap.epoch || null })}`,
      { cache: 'no-store' }
    );
    if (!res.ok) return;
    const parsed = parseBlocks(await res.arrayBuffer());
    const reset = parsed.epoch !== this.snap.epoch;
    if (reset) this.blocks.clear();
    const changed: MeshBlock[] = [];
    const removed: string[] = [];
    for (const b of parsed.blocks) {
      if ('removed' in b) {
        if (this.blocks.delete(b.key)) removed.push(b.key);
      } else {
        this.blocks.set(b.key, b);
        changed.push(b);
      }
    }
    const versionChanged = parsed.version !== this.snap.meshVersion || reset;
    this.snap.epoch = parsed.epoch;
    this.snap.meshVersion = parsed.version;
    if (reset || changed.length || removed.length) {
      const u = { reset, changed, removed };
      this.blockListeners.forEach((l) => l(u));
    }
    if (versionChanged) this.emit();
  }
}

const sources = new Map<string, SceneSource>();

export function sceneSource(mapId: string | null): SceneSource {
  const k = mapId ?? '';
  let s = sources.get(k);
  if (!s) {
    s = new SceneSource(mapId);
    sources.set(k, s);
  }
  return s;
}

export type { SceneSource };
