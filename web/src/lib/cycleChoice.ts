/** Cycle a discrete choice list; wraps at both ends. */
export function cycleChoice<T>(items: readonly T[], current: T, delta: number): T {
  if (!items.length) return current;
  const idx = items.indexOf(current);
  const start = idx < 0 ? 0 : idx;
  return items[(start + delta + items.length) % items.length]!;
}
