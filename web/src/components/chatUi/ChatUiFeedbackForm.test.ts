import { createApp, h, nextTick, ref } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import ChatUiFeedbackForm from "./ChatUiFeedbackForm.vue";
import type { UiBlock } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function mountForm(
  block: UiBlock,
  extra: Record<string, unknown> = {},
): { el: HTMLElement; feedback: string[]; vm: any } {
  root = document.createElement("div");
  document.body.appendChild(root);
  const feedback: string[] = [];
  let vm: any = null;
  app = createApp({
    render: () =>
      h(ChatUiFeedbackForm, {
        block,
        ...extra,
        onFeedback: (v: string) => feedback.push(v),
        ref: (instance: any) => {
          vm = instance;
        },
      }),
  });
  app.mount(root);
  return { el: root!, feedback, vm };
}

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

describe("ChatUiFeedbackForm (standalone ask_user surface)", () => {
  it("renders self-contained card chrome and submits all answers at once", async () => {
    const { el, feedback, vm } = mountForm(
      {
        kind: "feedback.form",
        payload: {
          prompt: "动手前先对齐",
          questions: [
            { label: "研究形态", type: "single_select", options: ["综述", "计算发现"] },
            { label: "物种范围", type: "multi_select", options: ["人类", "小鼠"] },
            { label: "补充约束", type: "text", placeholder: "可选" },
          ],
          submit_label: "开始",
        },
      },
      { variant: "dock" },
    );
    await nextTick();
    const card = el.querySelector(".ui-block.interactive.dock.feedback.form");
    expect(card).not.toBeNull();
    expect(el.querySelectorAll(".form-question").length).toBe(3);
    expect(
      el.querySelectorAll(".form-options.single .form-opt:not(.form-opt-other)").length,
    ).toBe(2);
    expect(el.querySelectorAll(".form-options.single .form-opt-other").length).toBe(1);
    expect(
      el.querySelectorAll(".form-options.multi .ms-option:not(.ms-option-other)").length,
    ).toBe(2);
    expect(el.querySelectorAll(".form-options.multi .ms-option-other").length).toBe(1);
    const textField = el.querySelector("textarea.form-text") as HTMLTextAreaElement;
    expect(textField).not.toBeNull();
    expect(textField.getAttribute("rows")).toBe("1");

    vm.selectSingle(0, "计算发现");
    vm.toggleMulti(1, "人类");
    vm.toggleMulti(1, "小鼠");
    vm.setText(2, "关注逆转");
    await nextTick();
    expect(vm.formCanSubmit).toBe(true);
    vm.submitForm();
    expect(feedback).toEqual(["研究形态: 计算发现\n物种范围: 人类, 小鼠\n补充约束: 关注逆转"]);
  });

  it("renders the question prompt as markdown without interactive file chips", async () => {
    const { el } = mountForm({
      kind: "feedback.form",
      payload: {
        prompt:
          "只交一次 `gromacs-analyze`，预计 **10–30 分钟**。\n\n- 产出：`distance.xvg`\n\n/workspace/out/distance.xvg",
        questions: [
          { label: "是否提交", type: "single_select", options: ["确认提交"], required: true },
        ],
      },
    });
    await nextTick();
    const body = el.querySelector(".form-prompt .markdown-body");
    expect(body).not.toBeNull();
    expect(body?.querySelector("code")?.textContent).toBe("gromacs-analyze");
    expect(body?.querySelector("strong")?.textContent).toBe("10–30 分钟");
    expect(body?.querySelector("li code")?.textContent).toBe("distance.xvg");
    expect(body?.textContent).not.toContain("**");
    expect(body?.textContent).not.toContain("`");
    expect(el.querySelector(".form-prompt .file-chip")).toBeNull();
    expect(body?.textContent).toContain("/workspace/out/distance.xvg");
  });

  it("keeps a fixed cancel that declines the whole form", async () => {
    const { el, feedback } = mountForm({
      kind: "feedback.form",
      payload: {
        questions: [
          { label: "是否提交", type: "single_select", options: ["确认提交"], required: true },
        ],
        submit_label: "提交测试答案",
      },
    });
    await nextTick();
    const cancel = el.querySelector(".form-cancel") as HTMLButtonElement;
    const submit = el.querySelector(".form-submit") as HTMLButtonElement;
    expect(cancel.textContent?.trim()).toBe("取消");
    expect(cancel.disabled).toBe(false);
    expect(submit.disabled).toBe(true);
    cancel.click();
    expect(feedback).toEqual(["取消"]);
  });

  it("lets user add free-form 'other' answers on select questions", async () => {
    const { el, feedback, vm } = mountForm({
      kind: "feedback.form",
      payload: {
        questions: [
          { label: "研究形态", type: "single_select", options: ["综述"], required: true },
          { label: "物种范围", type: "multi_select", options: ["人类"] },
        ],
      },
    });
    await nextTick();
    vm.toggleOther(0);
    vm.setOtherText(0, "机制通路挖掘");
    vm.toggleMulti(1, "人类");
    vm.toggleOther(1);
    vm.setOtherText(1, "斑马鱼");
    await nextTick();
    expect(el.querySelector(".form-other-text")).not.toBeNull();
    expect(vm.formCanSubmit).toBe(true);
    vm.submitForm();
    expect(feedback).toEqual(["研究形态: 机制通路挖掘\n物种范围: 人类, 斑马鱼"]);
  });

  it("blocks submit until required questions are answered", async () => {
    const { el, vm } = mountForm({
      kind: "feedback.form",
      payload: {
        questions: [
          { label: "研究形态", type: "single_select", options: ["综述"], required: true },
          { label: "备注", type: "text" },
        ],
      },
    });
    await nextTick();
    const submit = el.querySelector(".form-submit") as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect(vm.formCanSubmit).toBe(false);
    vm.selectSingle(0, "综述");
    await nextTick();
    expect(vm.formCanSubmit).toBe(true);
    expect(submit.disabled).toBe(false);
  });

  it("prefills defaults so the user can submit without retyping", async () => {
    const { el, feedback, vm } = mountForm({
      kind: "feedback.form",
      payload: {
        questions: [
          {
            label: "柔性模式",
            type: "single_select",
            options: ["半柔性", "刚性", "柔性受体"],
            default: "半柔性",
            required: true,
          },
          {
            label: "盒子边长",
            type: "text",
            default: [20, 20, 20],
            required: true,
          },
          {
            label: "输出",
            type: "multi_select",
            options: ["poses", "ranking"],
            default: ["poses", "ranking"],
          },
        ],
        submit_label: "确认提交",
      },
    });
    await nextTick();
    expect(vm.formAnswers[0]).toBe("半柔性");
    expect(vm.formAnswers[1]).toBe("20, 20, 20");
    expect(vm.formAnswers[2]).toEqual(["poses", "ranking"]);
    expect(vm.formCanSubmit).toBe(true);
    expect((el.querySelector(".form-submit") as HTMLButtonElement).disabled).toBe(false);
    vm.submitForm();
    expect(feedback).toEqual(["柔性模式: 半柔性\n盒子边长: 20, 20, 20\n输出: poses, ranking"]);
  });

  it("grows default other-text instead of clipping to one row", async () => {
    const longDefault =
      "可成药性与竞争格局：已知抑制剂/抗体/PROTAC、结合位点（如 CD63 界面）、在研管线与专利，机制与通路：MMP 依赖 vs 非 MMP 依赖（CD63/integrin/PI3K-AKT、STAT3、自噬）";
    const { el } = mountForm({
      kind: "feedback.form",
      payload: {
        questions: [
          {
            label: "研究目的",
            type: "multi_select",
            options: ["可成药性与竞争格局"],
            default: longDefault,
          },
        ],
      },
    });
    await nextTick();
    await nextTick();
    const field = el.querySelector(".form-other-text") as HTMLTextAreaElement;
    expect(field.value).toBe(longDefault);
    expect(field.style.height).toBeTruthy();
    expect(field.style.overflowY).toBe("hidden");
  });

  it("flattens newlines in text answers on submit", async () => {
    const { el, feedback, vm } = mountForm({
      kind: "feedback.form",
      payload: {
        questions: [{ label: "补充约束", type: "text" }],
      },
    });
    await nextTick();
    const field = el.querySelector("textarea.form-text") as HTMLTextAreaElement;
    expect(field.getAttribute("rows")).toBe("1");
    vm.setText(0, "第一行\n第二行");
    await nextTick();
    vm.submitForm();
    expect(feedback).toEqual(["补充约束: 第一行 第二行"]);
  });

  it("resets form answers when the block prop changes", async () => {
    const currentBlock = ref<UiBlock>({
      kind: "feedback.form",
      payload: {
        questions: [{ label: "问题一", type: "text", required: true }],
      },
    });
    let vm: any = null;
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatUiFeedbackForm, {
          block: currentBlock.value,
          ref: (instance: any) => {
            vm = instance;
          },
        }),
    });
    app.mount(root);
    await nextTick();
    vm.setText(0, "旧答案");
    await nextTick();
    expect(vm.formAnswers).toEqual(["旧答案"]);

    // SSE reconnect snapshot produces a new object reference with identical content:
    // user's in-progress answers must NOT be wiped!
    currentBlock.value = {
      kind: "feedback.form",
      payload: {
        questions: [{ label: "问题一", type: "text", required: true }],
      },
    };
    await nextTick();
    expect(vm.formAnswers).toEqual(["旧答案"]);

    // Switching to a different form block resets cleanly to the new block's defaults.
    currentBlock.value = {
      kind: "feedback.form",
      payload: {
        questions: [
          { label: "新问题", type: "single_select", options: ["选项A", "选项B"], default: "选项B" },
        ],
      },
    };
    await nextTick();
    expect(vm.formAnswers).toEqual(["选项B"]);
  });
});
