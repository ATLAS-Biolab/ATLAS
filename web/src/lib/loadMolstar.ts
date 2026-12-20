const MOLSTAR_VERSION = "4.18.0";
const MOLSTAR_JS = `https://cdn.jsdelivr.net/npm/molstar@${MOLSTAR_VERSION}/build/viewer/molstar.js`;
const MOLSTAR_CSS = `https://cdn.jsdelivr.net/npm/molstar@${MOLSTAR_VERSION}/build/viewer/molstar.css`;

export interface MolstarVolumeIsovalue {
  type: "relative" | "absolute";
  value: number;
  color: number;
  volumeIndex?: number;
}

export type MolstarRegionState = "full" | "collapsed" | "hidden";

export interface MolstarExtraStructure {
  url: string;
  format: string;
  isBinary: boolean;
  label?: string;
}

export interface MolstarViewerInstance {
  plugin: {
    clear: () => Promise<void>;
    /** Canvas resize only — does not refresh Mol* layout UI. */
    handleResize: () => void;
    layout: {
      state: {
        showControls: boolean;
        regionState: {
          top: MolstarRegionState;
          left: MolstarRegionState;
          right: MolstarRegionState;
          bottom: MolstarRegionState;
        };
      };
      /** Mutates layout state but does not notify React UI by itself. */
      setProps: (props: {
        showControls?: boolean;
        regionState?: Partial<{
          top: MolstarRegionState;
          left: MolstarRegionState;
          right: MolstarRegionState;
          bottom: MolstarRegionState;
        }>;
      }) => void;
      events: {
        updated: { next: (value: void) => void };
      };
    };
  };
  /** Emits layout.events.updated so side panels re-render, then canvas resizes. */
  handleResize: () => void;
  loadStructureFromUrl: (
    url: string,
    format?: string,
    isBinary?: boolean,
    options?: { label?: string },
  ) => Promise<void>;
  loadVolumeFromUrl: (
    data: { url: string; format: string; isBinary: boolean },
    isovalues: MolstarVolumeIsovalue[],
    options?: { entryId?: string | string[]; isLazy?: boolean },
  ) => Promise<void>;
  dispose: () => void;
}

export interface MolstarViewerOptions {
  layoutIsExpanded?: boolean;
  layoutShowControls?: boolean;
  layoutShowRemoteState?: boolean;
  layoutShowSequence?: boolean;
  layoutShowLog?: boolean;
  layoutShowLeftPanel?: boolean;
  collapseLeftPanel?: boolean;
  collapseRightPanel?: boolean;
  viewportShowExpand?: boolean;
  viewportShowControls?: boolean;
  viewportShowSettings?: boolean;
  viewportShowSelectionMode?: boolean;
  viewportShowAnimation?: boolean;
  viewportShowTrajectoryControls?: boolean;
  pdbProvider?: string;
}

export type MolstarLayoutRegions = {
  top: MolstarRegionState;
  left: MolstarRegionState;
  right: MolstarRegionState;
  bottom: MolstarRegionState;
};

/** Viewer.create 默认：结构预览开序列条 + 3D 点选；体积图由调用方把 top 藏掉。 */
export function molstarViewerCreateOptions(): MolstarViewerOptions {
  return {
    layoutIsExpanded: false,
    layoutShowControls: true,
    layoutShowRemoteState: false,
    layoutShowSequence: true,
    layoutShowLog: false,
    layoutShowLeftPanel: true,
    collapseLeftPanel: false,
    collapseRightPanel: true,
    viewportShowExpand: false,
    viewportShowControls: true,
    viewportShowSettings: false,
    viewportShowSelectionMode: true,
    viewportShowAnimation: false,
    viewportShowTrajectoryControls: false,
    pdbProvider: "rcsb",
  };
}

export function molstarLayoutRegionState(options: {
  showLeftPanel: boolean;
  showSequence: boolean;
}): MolstarLayoutRegions {
  return {
    top: options.showSequence ? "full" : "hidden",
    left: options.showLeftPanel ? "full" : "hidden",
    right: "hidden",
    bottom: "hidden",
  };
}

interface MolstarGlobal {
  Viewer: {
    create: (element: HTMLElement, options?: MolstarViewerOptions) => Promise<MolstarViewerInstance>;
  };
}

declare global {
  interface Window {
    molstar?: MolstarGlobal;
  }
}

let loadPromise: Promise<MolstarGlobal> | null = null;

function ensureStylesheet() {
  if (document.querySelector("link[data-molstar-css]")) return;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = MOLSTAR_CSS;
  link.dataset.molstarCss = "true";
  document.head.appendChild(link);
}

export function loadMolstar(): Promise<MolstarGlobal> {
  if (window.molstar?.Viewer) {
    ensureStylesheet();
    return Promise.resolve(window.molstar);
  }

  if (loadPromise) return loadPromise;

  loadPromise = new Promise((resolve, reject) => {
    ensureStylesheet();

    const script = document.createElement("script");
    script.src = MOLSTAR_JS;
    script.async = true;
    script.dataset.molstarJs = "true";
    script.onload = () => {
      if (window.molstar?.Viewer) {
        resolve(window.molstar);
      } else {
        loadPromise = null;
        script.remove();
        reject(new Error("Mol* script loaded but Viewer is missing"));
      }
    };
    script.onerror = () => {
      loadPromise = null;
      script.remove();
      reject(new Error("Failed to load Mol* script"));
    };
    document.head.appendChild(script);
  });

  return loadPromise;
}

/** Default isosurface so volume maps are visible after load. */
export const DEFAULT_VOLUME_ISOVALUES: MolstarVolumeIsovalue[] = [
  { type: "relative", value: 1.5, color: 0x3362b2 },
];
