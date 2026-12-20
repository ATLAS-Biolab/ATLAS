import { beforeAll } from "vitest";

// Node 22+ installs a global localStorage getter that stays undefined unless
// --localstorage-file is set. happy-dom then sees that getter and does not
// install its own, so component tests that touch the auth store crash.

function memoryStorage(): Storage {
  const data = new Map<string, string>();
  return {
    get length() {
      return data.size;
    },
    clear() {
      data.clear();
    },
    getItem(key: string) {
      return data.has(key) ? (data.get(key) ?? null) : null;
    },
    key(index: number) {
      return [...data.keys()][index] ?? null;
    },
    removeItem(key: string) {
      data.delete(key);
    },
    setItem(key: string, value: string) {
      data.set(key, String(value));
    },
  };
}

if (typeof globalThis.localStorage?.getItem !== "function") {
  const storage = memoryStorage();
  globalThis.localStorage = storage;
  const view = globalThis.window;
  if (view && typeof view.localStorage?.getItem !== "function") {
    try {
      Object.defineProperty(view, "localStorage", { configurable: true, value: storage });
    } catch {
      /* The window getter follows the global we just assigned. */
    }
  }
}

// happy-dom 17.x has two DOM spec divergences that break DOMPurify 3.4+:
// 1. Node.prototype.nodeName returns "" (subclasses override it), whereas DOMPurify
//    caches Node.prototype's getter directly for realm-safe clobbering defense.
// 2. NodeIterator delegates to TreeWalker and aborts traversal when DOMPurify detaches
//    a forbidden node mid-walk, skipping subsequent siblings.
function installHappyDomPurifyCompat() {
  if (typeof globalThis.Node === "undefined" || typeof globalThis.document === "undefined") {
    return;
  }
  const origNodeName = Object.getOwnPropertyDescriptor(globalThis.Node.prototype, "nodeName")?.get;
  const elTagName = Object.getOwnPropertyDescriptor(globalThis.Element.prototype, "tagName")?.get;
  const probe = globalThis.document.createElement("div");
  if (origNodeName && origNodeName.call(probe) === "") {
    Object.defineProperty(globalThis.Node.prototype, "nodeName", {
      configurable: true,
      get() {
        switch (this.nodeType) {
          case 1:
            return elTagName ? elTagName.call(this) : this.tagName;
          case 2:
            return this.name ?? "";
          case 3:
            return "#text";
          case 4:
            return "#cdata-section";
          case 7:
            return this.target ?? "";
          case 8:
            return "#comment";
          case 9:
            return "#document";
          case 10:
            return this.name ?? "";
          case 11:
            return "#document-fragment";
          default:
            return origNodeName.call(this);
        }
      },
    });
  }

  // Test if native createNodeIterator survives removing the current node mid-walk.
  const container = globalThis.document.createElement("div");
  container.innerHTML = "<span>a</span><b>b</b>";
  const probeIter = globalThis.document.createNodeIterator(
    container,
    globalThis.NodeFilter.SHOW_ELEMENT,
  );
  probeIter.nextNode(); // div
  const first = probeIter.nextNode(); // span
  first?.parentNode?.removeChild(first);
  const survived = probeIter.nextNode()?.nodeName === "B";
  if (!survived) {
    let proto: object | null = Object.getPrototypeOf(globalThis.document);
    while (proto && !Object.prototype.hasOwnProperty.call(proto, "createNodeIterator")) {
      proto = Object.getPrototypeOf(proto);
    }
    const targetProto = (proto ?? globalThis.Document.prototype) as {
      createNodeIterator: Document["createNodeIterator"];
    };
    const origCreate = targetProto.createNodeIterator;
    targetProto.createNodeIterator = function (
      root: Node,
      whatToShow = 0xffffffff,
      filter: NodeFilter | null = null,
    ): NodeIterator {
      if (!root) return origCreate.call(this, root, whatToShow, filter);
      const visited = new Set<Node>();
      const acceptFilter = (node: Node): boolean => {
        const bit = 1 << (node.nodeType - 1);
        if ((whatToShow & bit) === 0) return false;
        if (!filter) return true;
        const fn = typeof filter === "function" ? filter : filter.acceptNode;
        return typeof fn === "function" ? fn(node) === globalThis.NodeFilter.FILTER_ACCEPT : true;
      };
      const findNext = (node: Node): Node | null => {
        if (!visited.has(node) && acceptFilter(node)) {
          return node;
        }
        for (let child = node.firstChild; child; child = child.nextSibling) {
          const hit = findNext(child);
          if (hit) return hit;
        }
        return null;
      };
      return {
        root,
        whatToShow,
        filter,
        referenceNode: root,
        pointerBeforeReferenceNode: true,
        nextNode(): Node | null {
          const next = findNext(root);
          if (next) visited.add(next);
          return next;
        },
        previousNode(): Node | null {
          return null;
        },
        detach() {},
      } as unknown as NodeIterator;
    };
  }
}

installHappyDomPurifyCompat();

beforeAll(async () => {
  const { registerAllExtensions } = await import("@/extensions/bootstrap");
  registerAllExtensions();
});
