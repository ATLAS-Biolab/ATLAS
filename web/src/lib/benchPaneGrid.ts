/** Bench 三栏网格：预览开合用同单位的 px 轨道，才能过渡 grid-template-columns。 */

export interface BenchPaneGridInput {
  narrow: boolean;
  leftVisible: boolean;
  centerOpen: boolean;
  chatVisible: boolean;
  panesWidth: number;
  leftWidth: number;
  rightWidth: number;
  leftShare: number;
}

function px(value: number): string {
  return `${Math.max(0, Math.round(value))}px`;
}

/** 预览打开时中栏应占的宽度，开合动画里给内容定宽以免被压扁。 */
export function benchCenterOpenWidth(input: Pick<BenchPaneGridInput, "panesWidth" | "leftWidth" | "rightWidth">): number {
  return Math.max(0, input.panesWidth - input.leftWidth - input.rightWidth);
}

export function benchThreeColumns(input: BenchPaneGridInput): [number, number, number] {
  const width = Math.max(1, input.panesWidth);
  if (input.centerOpen) {
    const left = input.leftWidth;
    const chat = input.rightWidth;
    return [left, Math.max(0, width - left - chat), chat];
  }
  const left = width * input.leftShare;
  return [left, 0, width - left];
}

export function benchPaneGridTemplate(input: BenchPaneGridInput): string | undefined {
  if (input.narrow) return undefined;
  const { leftVisible, centerOpen, chatVisible, panesWidth, leftWidth, rightWidth, leftShare } = input;

  if (leftVisible && chatVisible) {
    if (panesWidth < 12) {
      return centerOpen
        ? `${leftWidth}px minmax(0, 1fr) ${rightWidth}px`
        : `${leftShare}fr 0px ${1 - leftShare}fr`;
    }
    const [left, center, chat] = benchThreeColumns(input);
    return `${px(left)} ${px(center)} ${px(chat)}`;
  }
  if (leftVisible && (centerOpen || chatVisible)) {
    return `${leftWidth}px minmax(0, 1fr)`;
  }
  if (centerOpen && chatVisible) {
    return `minmax(0, 1fr) ${rightWidth}px`;
  }
  return "minmax(0, 1fr)";
}
