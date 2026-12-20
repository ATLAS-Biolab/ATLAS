import { registerCoreExtensions } from "@/extensions/core";
import { registerPharmaExtension } from "@/extensions/pharma";

/**
 * Registers all default built-in platform + vertical extensions.
 * Core host modules never import vertical packs directly; removing
 * `registerPharmaExtension()` cleanly builds a domain-neutral core workbench.
 */
export function registerAllExtensions(): void {
  registerCoreExtensions();
  registerPharmaExtension();
}
