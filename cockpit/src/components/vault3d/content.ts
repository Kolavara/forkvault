// Pure scene-content builder for the 3D vault: no renderer, no DOM, so it is testable in jsdom.
// Everything it allocates is tracked in `disposables` and freed by `disposeContent`.
import {
  AdditiveBlending,
  BoxGeometry,
  CanvasTexture,
  CubicBezierCurve3,
  EdgesGeometry,
  Group,
  LineBasicMaterial,
  LineSegments,
  Mesh,
  MeshBasicMaterial,
  MeshPhysicalMaterial,
  PlaneGeometry,
  SRGBColorSpace,
  Sprite,
  SpriteMaterial,
  TubeGeometry,
  Vector3,
  type Material,
} from "three";
import { RoundedBoxGeometry } from "three/addons/geometries/RoundedBoxGeometry.js";
import type { GraphModel, GraphNode, Tone } from "../../lib/graph";

export const SCALE = 1 / 48; // layout px -> world units
export const BLOCK = { w: 2.6, h: 0.5, d: 1.15 } as const;
export const ROOT_SCALE = 0.7; // the root block is narrower than a checkpoint
export const LABEL_H = 0.019; // head tag height as a fraction of the view (sizeAttenuation off)
export const LANE_LIFT = 0.55; // forks float above main, one level per lane

export const COLORS = {
  canvas: 0x08090b,
  grid: 0x151820,
  gridMajor: 0x1f242e,
  obsidian: 0x0e1014,
  white: 0xf0f2f5,
  secondary: 0x8a93a5,
  tick: 0x525b6c,
  signal: 0xff4d2e,
  commit: 0x1fbf75,
  staged: 0xe5a93c,
  branch: 0x4c9aff,
} as const;

export const TONE_HEX: Record<Tone, number> = {
  committed: COLORS.commit,
  active: COLORS.branch,
  staged: COLORS.staged,
  blocked: COLORS.signal,
  root: COLORS.tick,
};

const EDGE_HEX = { committed: COLORS.commit, main: COLORS.secondary, branch: COLORS.branch, blocked: COLORS.signal } as const;

export interface Content {
  group: Group;
  positions: Map<string, Vector3>; // block centers
  pickables: Mesh[];
  idOf: Map<Mesh, string>;
  curves: Map<string, { curve: CubicBezierCurve3; color: number; target: string }>;
  cages: LineSegments[];
  disposables: Set<{ dispose(): void }>;
  bounds: { min: Vector3; max: Vector3 };
}

export function laneLevels(graph: GraphModel): Map<string, number> {
  const levels = new Map<string, number>([["main", 0]]);
  for (const n of [...graph.nodes].sort((a, b) => a.x - b.x)) if (!levels.has(n.lane)) levels.set(n.lane, levels.size);
  return levels;
}

export function worldPosition(n: GraphNode, level: number): Vector3 {
  return new Vector3(n.x * SCALE, level * LANE_LIFT + BLOCK.h / 2, n.y * SCALE);
}

function context2d(canvas: HTMLCanvasElement): CanvasRenderingContext2D | null {
  try {
    return canvas.getContext("2d");
  } catch {
    return null; // jsdom without the canvas package
  }
}

function labelTexture(text: string, color: string): CanvasTexture | null {
  if (typeof document === "undefined") return null;
  const canvas = document.createElement("canvas");
  const ctx = context2d(canvas);
  if (!ctx) return null;
  const font = "500 44px 'JetBrains Mono', ui-monospace, monospace";
  ctx.font = font;
  const w = Math.ceil(ctx.measureText(text).width) + 36;
  canvas.width = w;
  canvas.height = 72;
  ctx.font = font;
  ctx.fillStyle = "#08090b";
  ctx.fillRect(0, 0, w, 72);
  ctx.strokeStyle = color;
  ctx.lineWidth = 3;
  ctx.strokeRect(1.5, 1.5, w - 3, 69);
  ctx.fillStyle = color;
  ctx.textBaseline = "middle";
  ctx.fillText(text, 18, 38);
  const texture = new CanvasTexture(canvas);
  texture.colorSpace = SRGBColorSpace;
  texture.anisotropy = 4;
  return texture;
}

/** A soft radial falloff, tinted per tone by the material: the light pool under each block. */
function glowTexture(): CanvasTexture | null {
  if (typeof document === "undefined") return null;
  const canvas = document.createElement("canvas");
  const ctx = context2d(canvas);
  if (!ctx) return null;
  canvas.width = 128;
  canvas.height = 128;
  const g = ctx.createRadialGradient(64, 64, 0, 64, 64, 64);
  g.addColorStop(0, "rgba(255,255,255,0.9)");
  g.addColorStop(0.35, "rgba(255,255,255,0.32)");
  g.addColorStop(1, "rgba(255,255,255,0)");
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 128, 128);
  const texture = new CanvasTexture(canvas);
  texture.colorSpace = SRGBColorSpace;
  return texture;
}

/** Crisp outline of a box (the temporary solid is freed immediately). */
export function boxEdges(w: number, h: number, d: number): EdgesGeometry {
  const box = new BoxGeometry(w, h, d);
  const edges = new EdgesGeometry(box);
  box.dispose();
  return edges;
}

export function buildContent(graph: GraphModel): Content {
  const disposables = new Set<{ dispose(): void }>();
  const track = <T extends { dispose(): void }>(x: T): T => (disposables.add(x), x);
  const group = new Group();
  group.name = "vault-content";
  const levels = laneLevels(graph);
  const positions = new Map<string, Vector3>();
  const pickables: Mesh[] = [];
  const idOf = new Map<Mesh, string>();
  const cages: LineSegments[] = [];
  const curves: Content["curves"] = new Map();

  const blockGeo = track(new RoundedBoxGeometry(BLOCK.w, BLOCK.h, BLOCK.d, 3, 0.07));
  const rootGeo = track(new RoundedBoxGeometry(BLOCK.w * ROOT_SCALE, BLOCK.h * 0.8, BLOCK.d * 0.8, 3, 0.07));
  const edgeGeo = track(boxEdges(BLOCK.w * 1.004, BLOCK.h * 1.004, BLOCK.d * 1.004));
  const rootEdgeGeo = track(boxEdges(BLOCK.w * 0.704, BLOCK.h * 0.804, BLOCK.d * 0.804));
  const cageGeo = track(boxEdges(BLOCK.w * 1.28, BLOCK.h * 2.2, BLOCK.d * 1.5));
  const stripGeo = track(new BoxGeometry(BLOCK.w * 0.92, 0.035, 0.05));
  const railGeo = track(new BoxGeometry(0.06, 0.04, BLOCK.d * 0.78));
  // Obsidian with a faint inner light in the checkpoint's tone (well under the bloom threshold).
  const obsidians = new Map<number, MeshPhysicalMaterial>();
  const obsidianFor = (hex: number) =>
    obsidians.get(hex) ??
    obsidians
      .set(hex, track(new MeshPhysicalMaterial({ color: COLORS.obsidian, emissive: hex, emissiveIntensity: 0.07, metalness: 0.35, roughness: 0.3, clearcoat: 0.8, clearcoatRoughness: 0.18 })))
      .get(hex)!;
  const ghost = track(new MeshBasicMaterial({ color: COLORS.signal, transparent: true, opacity: 0.12, depthWrite: false }));
  const glowTex = glowTexture();
  if (glowTex) track(glowTex);
  const glowGeo = track(new PlaneGeometry(BLOCK.w * 2.1, BLOCK.d * 2.8));
  glowGeo.rotateX(-Math.PI / 2);
  const glowMats = new Map<number, MeshBasicMaterial>();
  const glowMat = (hex: number) =>
    glowMats.get(hex) ??
    glowMats.set(hex, track(new MeshBasicMaterial({ color: hex, map: glowTex, transparent: true, opacity: 0.8, blending: AdditiveBlending, depthWrite: false }))).get(hex)!;
  const lineMats = new Map<number, LineBasicMaterial>();
  const lineMat = (hex: number) => lineMats.get(hex) ?? lineMats.set(hex, track(new LineBasicMaterial({ color: hex }))).get(hex)!;
  const stripMats = new Map<number, MeshBasicMaterial>();
  const stripMat = (hex: number) => stripMats.get(hex) ?? stripMats.set(hex, track(new MeshBasicMaterial({ color: hex }))).get(hex)!;

  const min = new Vector3(Infinity, 0, Infinity);
  const max = new Vector3(-Infinity, 0, -Infinity);
  for (const n of graph.nodes) {
    const pos = worldPosition(n, levels.get(n.lane) ?? 0);
    positions.set(n.id, pos);
    min.min(pos);
    max.max(pos);
    const isRoot = n.summary?.kind === "root";
    const hex = TONE_HEX[n.tone];
    const block = new Mesh(n.kind === "attempt" ? blockGeo : isRoot ? rootGeo : blockGeo, n.kind === "attempt" ? ghost : obsidianFor(hex));
    block.position.copy(pos);
    block.name = n.id;
    pickables.push(block);
    idOf.set(block, n.id);
    group.add(block);

    if (glowTex) {
      const pool = new Mesh(glowGeo, glowMat(hex));
      pool.position.set(pos.x, 0.012, pos.z);
      pool.raycast = () => undefined;
      group.add(pool);
    }

    const outline = new LineSegments(isRoot ? rootEdgeGeo : edgeGeo, lineMat(hex));
    outline.position.copy(pos);
    outline.raycast = () => undefined;
    group.add(outline);

    if (n.kind === "attempt") {
      const cageMat = track(new LineBasicMaterial({ color: COLORS.signal, transparent: true, opacity: 0.9 }));
      const cage = new LineSegments(cageGeo, cageMat);
      cage.position.copy(pos);
      cage.raycast = () => undefined;
      cages.push(cage);
      group.add(cage);
    } else if (!isRoot) {
      const strip = new Mesh(stripGeo, stripMat(hex));
      strip.position.set(pos.x, pos.y + BLOCK.h / 2 + 0.02, pos.z + BLOCK.d / 2 - 0.06);
      strip.raycast = () => undefined;
      const rail = new Mesh(railGeo, stripMat(hex));
      rail.position.set(pos.x - BLOCK.w / 2 + 0.12, pos.y + BLOCK.h / 2 + 0.02, pos.z);
      rail.raycast = () => undefined;
      group.add(strip, rail);
    }

    n.heads.forEach((head, i) => {
      const texture = labelTexture(head, head === "main" ? "#8a93a5" : "#4c9aff");
      if (!texture) return;
      track(texture);
      // Screen-sized tags (no attenuation) stay legible at any zoom; they draw over geometry so a
      // head label is never hidden behind a neighbour's block. Several heads stack upwards.
      const material = new SpriteMaterial({ map: texture, depthWrite: false, depthTest: false, sizeAttenuation: false });
      const sprite = new Sprite(track(material));
      sprite.scale.set(LABEL_H * (texture.image.width / 72), LABEL_H, 1);
      sprite.center.set(0, -0.25 - i * 1.15);
      sprite.position.set(pos.x - BLOCK.w / 2, pos.y + BLOCK.h / 2, pos.z);
      sprite.renderOrder = 10;
      sprite.raycast = () => undefined;
      group.add(sprite);
    });
  }

  for (const e of graph.edges) {
    const a = positions.get(e.source);
    const b = positions.get(e.target);
    if (!a || !b) continue;
    // Edges meet each block's real face: the root is narrower, so a fixed half-width left a gap.
    const halfWidth = (id: string) => (graph.byId.get(id)?.summary?.kind === "root" ? BLOCK.w * ROOT_SCALE : BLOCK.w) / 2;
    const start = new Vector3(a.x + halfWidth(e.source), a.y - BLOCK.h * 0.25, a.z);
    const end = new Vector3(b.x - halfWidth(e.target), b.y - BLOCK.h * 0.25, b.z);
    const mid = (end.x - start.x) / 2;
    const curve = new CubicBezierCurve3(start, new Vector3(start.x + mid, start.y, start.z), new Vector3(end.x - mid, end.y, end.z), end);
    const color = EDGE_HEX[e.tone];
    curves.set(e.id, { curve, color, target: e.target });
    const core = new Mesh(
      track(new TubeGeometry(curve, 40, e.kind === "attempt" ? 0.018 : 0.028, 6, false)),
      track(new MeshBasicMaterial({ color, transparent: e.kind === "attempt", opacity: e.kind === "attempt" ? 0.7 : 1 })),
    );
    const halo = new Mesh(
      track(new TubeGeometry(curve, 40, 0.09, 8, false)),
      track(new MeshBasicMaterial({ color, transparent: true, opacity: 0.14, depthWrite: false })),
    );
    core.raycast = () => undefined;
    halo.raycast = () => undefined;
    group.add(core, halo);
  }

  if (!Number.isFinite(min.x)) {
    min.set(-1, 0, -1);
    max.set(1, 0, 1);
  }
  return { group, positions, pickables, idOf, curves, cages, disposables, bounds: { min, max } };
}

export function disposeContent(content: Content): void {
  content.group.removeFromParent();
  for (const d of content.disposables) d.dispose();
  content.disposables.clear();
}

/** Every geometry/material/texture reachable from an object (used to verify disposal in tests). */
export function collectResources(root: Group): Set<{ dispose(): void }> {
  const out = new Set<{ dispose(): void }>();
  root.traverse((obj) => {
    const o = obj as Partial<Mesh> & { material?: Material | Material[] };
    if (o.geometry) out.add(o.geometry);
    const mats = Array.isArray(o.material) ? o.material : o.material ? [o.material] : [];
    for (const m of mats) {
      out.add(m);
      const map = (m as SpriteMaterial).map;
      if (map) out.add(map);
    }
  });
  return out;
}
