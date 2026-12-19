// The 3D vault runtime: renderer, camera, orbit controls, picking, animation, and full disposal.
import {
  ACESFilmicToneMapping,
  DirectionalLight,
  Fog,
  GridHelper,
  HemisphereLight,
  LineBasicMaterial,
  LineDashedMaterial,
  LineSegments,
  Mesh,
  MeshBasicMaterial,
  PMREMGenerator,
  PerspectiveCamera,
  Raycaster,
  SRGBColorSpace,
  Scene,
  SphereGeometry,
  Timer,
  Vector2,
  Vector3,
  WebGLRenderer,
  type Material,
  type Texture,
} from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import type { GraphModel } from "../../lib/graph";
import { BLOCK, COLORS, boxEdges, buildContent, disposeContent, type Content } from "./content";

export interface SceneCallbacks {
  onHover(id: string | null, clientX: number, clientY: number): void;
  onPick(id: string | null, shift: boolean): void;
}

export interface Marks {
  selected: string | null;
  a: string | null;
  b: string | null;
  recent: ReadonlySet<string>;
}

const FOV = 38;
const VIEW_DIR = new Vector3(0.42, 0.82, 1).normalize(); // elevated three-quarter view, off-axis
const MAX_FIT_DISTANCE = 64;

export class VaultScene {
  private readonly renderer: WebGLRenderer;
  private readonly scene = new Scene();
  private readonly camera = new PerspectiveCamera(FOV, 1, 0.1, 600);
  private readonly controls: OrbitControls;
  private readonly raycaster = new Raycaster();
  private readonly pointer = new Vector2();
  private readonly timer = new Timer();
  private readonly envTexture: Texture;
  private readonly persistent: { dispose(): void }[] = [];
  private readonly selectMark: LineSegments;
  private readonly hoverMark: LineSegments;
  private readonly compareMarks: [LineSegments, LineSegments];
  private readonly fog = new Fog(COLORS.canvas, 30, 120);
  private readonly pulseGeo = new SphereGeometry(0.075, 12, 8);
  private pulses: Mesh[] = [];
  private content: Content | null = null;
  private marks: Marks = { selected: null, a: null, b: null, recent: new Set() };
  private frame = 0;
  private dirty = true;
  private flight: { from: Vector3; to: Vector3; camFrom: Vector3; camTo: Vector3; t: number } | null = null;
  private down: { x: number; y: number } | null = null;
  private hovered: string | null = null;

  constructor(
    private readonly canvas: HTMLCanvasElement,
    private readonly callbacks: SceneCallbacks,
    private readonly reducedMotion: boolean,
  ) {
    this.renderer = new WebGLRenderer({ canvas, antialias: true, powerPreference: "high-performance" });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.renderer.outputColorSpace = SRGBColorSpace;
    this.renderer.toneMapping = ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.05;
    this.scene.background = null;
    this.renderer.setClearColor(COLORS.canvas, 1);
    this.scene.fog = this.fog;

    const pmrem = new PMREMGenerator(this.renderer);
    const room = new RoomEnvironment();
    this.envTexture = pmrem.fromScene(room, 0.04).texture;
    room.traverse((o) => {
      const m = o as Mesh;
      m.geometry?.dispose();
      (m.material as Material | undefined)?.dispose();
    });
    pmrem.dispose();
    this.scene.environment = this.envTexture;
    this.scene.environmentIntensity = 0.35;

    this.scene.add(new HemisphereLight(0x8a93a5, 0x08090b, 0.55));
    const key = new DirectionalLight(0xffffff, 1.4);
    key.position.set(6, 14, 9);
    this.scene.add(key);

    const grid = new GridHelper(240, 80, COLORS.gridMajor, COLORS.grid);
    grid.position.y = -0.02;
    this.scene.add(grid);
    this.persistent.push(grid.geometry, grid.material, this.pulseGeo);

    const markGeo = boxEdges(BLOCK.w * 1.14, BLOCK.h * 1.5, BLOCK.d * 1.3);
    const markMat = new LineBasicMaterial({ color: COLORS.white });
    const hoverMat = new LineBasicMaterial({ color: COLORS.secondary, transparent: true, opacity: 0.7 });
    const compareMat = new LineDashedMaterial({ color: COLORS.white, dashSize: 0.12, gapSize: 0.08 });
    this.persistent.push(markGeo, markMat, hoverMat, compareMat);
    this.selectMark = new LineSegments(markGeo, markMat);
    this.hoverMark = new LineSegments(markGeo, hoverMat);
    this.compareMarks = [new LineSegments(markGeo, compareMat), new LineSegments(markGeo, compareMat)];
    for (const m of [this.selectMark, this.hoverMark, ...this.compareMarks]) {
      m.computeLineDistances();
      m.visible = false;
      m.raycast = () => undefined;
      this.scene.add(m);
    }

    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = !reducedMotion;
    this.controls.dampingFactor = 0.09;
    this.controls.maxPolarAngle = Math.PI * 0.47; // never go under the floor
    this.controls.minDistance = 3;
    this.controls.maxDistance = 160;
    this.controls.addEventListener("change", this.invalidate);

    canvas.addEventListener("pointermove", this.onPointerMove);
    canvas.addEventListener("pointerdown", this.onPointerDown);
    canvas.addEventListener("pointerup", this.onPointerUp);
    canvas.addEventListener("pointerleave", this.onPointerLeave);
    this.loop();
  }

  // ------------------------------------------------------------------ public API
  setGraph(graph: GraphModel, fit: boolean): void {
    if (this.content) disposeContent(this.content);
    this.clearPulses();
    this.content = buildContent(graph);
    this.scene.add(this.content.group);
    this.applyMarks();
    if (fit) this.resetCamera(true);
    this.invalidate();
  }

  setMarks(marks: Marks): void {
    this.marks = marks;
    this.applyMarks();
    this.invalidate();
  }

  resize(width: number, height: number): void {
    if (width === 0 || height === 0) return;
    this.renderer.setSize(width, height, false);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    this.invalidate();
  }

  resetCamera(instant = false): void {
    const b = this.content?.bounds;
    if (!b) return;
    const center = new Vector3().addVectors(b.min, b.max).multiplyScalar(0.5);
    const radius = 0.5 * Math.hypot(b.max.x - b.min.x + BLOCK.w, b.max.z - b.min.z + BLOCK.d * 2, b.max.y - b.min.y);
    const vfov = (FOV * Math.PI) / 180;
    const hfov = 2 * Math.atan(Math.tan(vfov / 2) * this.camera.aspect);
    // Bounding-sphere fit, capped: a long history stays legible and trails off into the fog rather
    // than shrinking every block to a few pixels. Orbit and zoom reach the rest.
    const distance = Math.min((radius / Math.sin(Math.min(vfov, hfov) / 2)) * 0.92, MAX_FIT_DISTANCE);
    this.flyTo(center, center.clone().addScaledVector(VIEW_DIR, Math.max(distance, 8)), instant);
  }

  focus(id: string): void {
    const pos = this.content?.positions.get(id);
    if (!pos) return;
    const offset = this.camera.position.clone().sub(this.controls.target);
    const distance = Math.min(offset.length(), 14);
    this.flyTo(pos.clone(), pos.clone().addScaledVector(offset.normalize(), distance), false);
  }

  dispose(): void {
    cancelAnimationFrame(this.frame);
    this.canvas.removeEventListener("pointermove", this.onPointerMove);
    this.canvas.removeEventListener("pointerdown", this.onPointerDown);
    this.canvas.removeEventListener("pointerup", this.onPointerUp);
    this.canvas.removeEventListener("pointerleave", this.onPointerLeave);
    this.controls.removeEventListener("change", this.invalidate);
    this.controls.dispose();
    if (this.content) disposeContent(this.content);
    this.clearPulses();
    for (const d of this.persistent) d.dispose();
    this.envTexture.dispose();
    this.scene.clear();
    this.renderer.renderLists.dispose();
    this.renderer.dispose();
    this.renderer.forceContextLoss();
    this.timer.dispose();
  }

  // ------------------------------------------------------------------ internals
  private readonly invalidate = (): void => {
    this.dirty = true;
  };

  private flyTo(target: Vector3, camera: Vector3, instant: boolean): void {
    if (instant || this.reducedMotion) {
      this.controls.target.copy(target);
      this.camera.position.copy(camera);
      this.controls.update();
      this.flight = null;
    } else {
      this.flight = { from: this.controls.target.clone(), to: target, camFrom: this.camera.position.clone(), camTo: camera, t: 0 };
    }
    this.invalidate();
  }

  private applyMarks(): void {
    const place = (mark: LineSegments, id: string | null) => {
      const pos = id ? this.content?.positions.get(id) : undefined;
      mark.visible = pos !== undefined;
      if (pos) mark.position.copy(pos);
    };
    place(this.selectMark, this.marks.selected);
    place(this.compareMarks[0], this.marks.a);
    place(this.compareMarks[1], this.marks.b);
    place(this.hoverMark, this.hovered !== this.marks.selected ? this.hovered : null);
    this.clearPulses();
    if (this.reducedMotion || !this.content) return;
    for (const [, edge] of this.content.curves) {
      if (!this.marks.recent.has(edge.target)) continue;
      const pulse = new Mesh(this.pulseGeo, new MeshBasicMaterial({ color: edge.color }));
      pulse.userData.curve = edge.curve;
      pulse.raycast = () => undefined;
      this.pulses.push(pulse);
      this.scene.add(pulse);
    }
  }

  private clearPulses(): void {
    for (const p of this.pulses) {
      p.removeFromParent();
      (p.material as Material).dispose();
    }
    this.pulses = [];
  }

  private loop = (timestamp?: number): void => {
    this.frame = requestAnimationFrame(this.loop);
    this.timer.update(timestamp);
    const dt = Math.min(this.timer.getDelta(), 0.1);
    const t = this.timer.getElapsed();
    if (this.flight) {
      const f = this.flight;
      f.t = Math.min(1, f.t + dt / 0.45);
      const k = 1 - Math.pow(1 - f.t, 3);
      this.controls.target.lerpVectors(f.from, f.to, k);
      this.camera.position.lerpVectors(f.camFrom, f.camTo, k);
      if (f.t >= 1) this.flight = null;
      this.dirty = true;
    }
    if (!this.reducedMotion && this.content) {
      for (const [i, cage] of this.content.cages.entries()) {
        (cage.material as LineBasicMaterial).opacity = 0.45 + 0.45 * (0.5 + 0.5 * Math.sin(t * 3.2 + i));
      }
      for (const p of this.pulses) p.position.copy((p.userData.curve as { getPointAt(u: number): Vector3 }).getPointAt((t * 0.7) % 1));
      if (this.content.cages.length || this.pulses.length) this.dirty = true;
    }
    if (this.controls.update()) this.dirty = true;
    if (!this.dirty) return;
    this.dirty = false;
    // Fog follows the orbit distance: the subject stays crisp at any zoom, only the far floor fades.
    const d = this.camera.position.distanceTo(this.controls.target);
    this.fog.near = d * 0.9;
    this.fog.far = d * 2.6 + 20;
    this.renderer.render(this.scene, this.camera);
  };

  private pick(clientX: number, clientY: number): string | null {
    if (!this.content) return null;
    const rect = this.canvas.getBoundingClientRect();
    this.pointer.set(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
    this.raycaster.setFromCamera(this.pointer, this.camera);
    const hit = this.raycaster.intersectObjects(this.content.pickables, false)[0];
    return hit ? (this.content.idOf.get(hit.object as Mesh) ?? null) : null;
  }

  private readonly onPointerMove = (e: PointerEvent): void => {
    const id = this.pick(e.clientX, e.clientY);
    if (id !== this.hovered) {
      this.hovered = id;
      this.canvas.style.cursor = id ? "pointer" : "grab";
      this.applyMarks();
      this.invalidate();
    }
    this.callbacks.onHover(id, e.clientX, e.clientY);
  };

  private readonly onPointerDown = (e: PointerEvent): void => {
    this.down = { x: e.clientX, y: e.clientY };
  };

  private readonly onPointerUp = (e: PointerEvent): void => {
    const d = this.down;
    this.down = null;
    if (!d || Math.hypot(e.clientX - d.x, e.clientY - d.y) > 4) return; // that was an orbit drag
    this.callbacks.onPick(this.pick(e.clientX, e.clientY), e.shiftKey);
  };

  private readonly onPointerLeave = (): void => {
    this.hovered = null;
    this.applyMarks();
    this.invalidate();
    this.callbacks.onHover(null, 0, 0);
  };
}
