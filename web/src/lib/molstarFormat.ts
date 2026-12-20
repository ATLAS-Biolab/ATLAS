/** Mol* single-file preview mapping for structure / volume formats (phase 1). */

export type MolstarAssetKind = "structure" | "volume";

export interface MolstarFormatSpec {
  kind: MolstarAssetKind;
  /** Mol* BuiltInTrajectoryFormat / BuildInVolumeFormat id */
  format: string;
  isBinary: boolean;
}

/** Extensions opened in the Mol* preview pane. */
export const MOLSTAR_EXTENSIONS = new Set([
  // structure
  "pdb",
  "ent",
  "pdbqt",
  "cif",
  "mmcif",
  "mcif",
  "mol",
  "sdf",
  "sd",
  "mol2",
  "gro",
  "xyz",
  "pqr",
  // volume
  "mrc",
  "map",
  "ccp4",
  "dx",
  "dxbin",
  "cube",
  "cub",
]);

const STRUCTURE: Record<string, MolstarFormatSpec> = {
  pdb: { kind: "structure", format: "pdb", isBinary: false },
  ent: { kind: "structure", format: "pdb", isBinary: false },
  // PQR is PDB-like; Mol* viewer accepts it best as pdb for atom display.
  pqr: { kind: "structure", format: "pdb", isBinary: false },
  pdbqt: { kind: "structure", format: "pdbqt", isBinary: false },
  cif: { kind: "structure", format: "mmcif", isBinary: false },
  mmcif: { kind: "structure", format: "mmcif", isBinary: false },
  mcif: { kind: "structure", format: "mmcif", isBinary: false },
  mol: { kind: "structure", format: "mol", isBinary: false },
  sdf: { kind: "structure", format: "sdf", isBinary: false },
  sd: { kind: "structure", format: "sdf", isBinary: false },
  mol2: { kind: "structure", format: "mol2", isBinary: false },
  gro: { kind: "structure", format: "gro", isBinary: false },
  xyz: { kind: "structure", format: "xyz", isBinary: false },
};

const VOLUME: Record<string, MolstarFormatSpec> = {
  mrc: { kind: "volume", format: "ccp4", isBinary: true },
  map: { kind: "volume", format: "ccp4", isBinary: true },
  ccp4: { kind: "volume", format: "ccp4", isBinary: true },
  dx: { kind: "volume", format: "dx", isBinary: false },
  dxbin: { kind: "volume", format: "dxbin", isBinary: true },
  cube: { kind: "volume", format: "cube", isBinary: false },
  cub: { kind: "volume", format: "cube", isBinary: false },
};

export function molstarFormatFromExt(ext: string): MolstarFormatSpec | null {
  const key = ext.toLowerCase();
  return STRUCTURE[key] || VOLUME[key] || null;
}

export function isMolstarExtension(ext: string): boolean {
  return MOLSTAR_EXTENSIONS.has(ext.toLowerCase());
}
