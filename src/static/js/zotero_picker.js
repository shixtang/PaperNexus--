/* Shared Zotero collection tree/search picker used by Explorer and 新刊速览. */
"use strict";
const ZoteroPicker = (() => {
  function normalize(rows) {
    const list = (Array.isArray(rows) ? rows : [])
      .filter(row => row && typeof row === "object" && row.key)
      .map(row => ({
        key: String(row.key),
        name: String(row.name ?? ""),
        parent: String(row.parent ?? row.parentCollection ?? ""),
      }));
    const byKey = new Map(list.map(row => [row.key, row]));
    const children = new Map();
    for (const row of list) {
      const names = [row.name];
      const seen = new Set([row.key]);
      let parent = byKey.get(row.parent);
      while (parent && !seen.has(parent.key)) {
        names.unshift(parent.name);
        seen.add(parent.key);
        parent = byKey.get(parent.parent);
      }
      row.path = names.join(" / ");
      const parentKey = byKey.has(row.parent) ? row.parent : "";
      if (!children.has(parentKey)) children.set(parentKey, []);
      children.get(parentKey).push(row);
    }
    return {rows: list, byKey, children};
  }

  function create(opts) {
    const els = opts.els || {};
    const rootLabel = opts.rootLabel || "使用默认分类";
    const emptyTarget = opts.emptyTarget || "default";
    const newParentLabel = opts.newParentLabel || "我的文库";
    let index = normalize([]);
    let rows = [];
    let current = null;
    let loaded = false;
    let loading = false;
    let loadError = "";
    let loadSeq = 0;
    const expanded = new Set();

    const parentPath = () => current ? current.path : newParentLabel;
    const childVisible = () => !!(els.child && !els.child.hidden);
    const newName = () => els.child ? els.child.value.trim() : "";
    const selectedLabel = () => {
      if (childVisible()) {
        const name = newName() || "请输入新分类名";
        return `${parentPath()} / ${name}`;
      }
      return current ? current.path : rootLabel;
    };
    const state = () => ({
      current,
      childVisible: childVisible(),
      newName: newName(),
      path: current ? current.path : "",
      label: selectedLabel(),
      rows,
      loaded,
      loading,
      error: loadError,
    });

    function canConfirm() {
      if (opts.requireLoaded && (!loaded || loading || loadError)) return false;
      if (opts.canConfirm) return !!opts.canConfirm(state());
      return !(childVisible() && !newName());
    }

    function update() {
      if (els.chosen) els.chosen.textContent = current ? current.path : rootLabel;
      if (els.addChild) {
        els.addChild.textContent = !childVisible()
          ? (current ? "＋ 新建子分类" : "＋ 新建顶级分类")
          : "取消新建";
      }
      if (els.destination) {
        if (opts.destinationText) {
          els.destination.textContent = opts.destinationText(state());
        } else {
          els.destination.textContent = childVisible()
            ? `${parentPath()} / ${newName() || "请输入新分类名"}（确认时创建，同级同名则复用）`
            : "";
        }
      }
      if (els.confirm) els.confirm.disabled = !canConfirm();
      if (opts.onChange) opts.onChange(state(), canConfirm());
    }

    function button(text, fn) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = text;
      b.onclick = fn;
      return b;
    }

    function draw() {
      if (!els.tree) return;
      const q = els.search ? els.search.value.trim().toLowerCase() : "";
      els.tree.replaceChildren();
      function line(row, depth) {
        const div = document.createElement("div");
        div.style.paddingLeft = `${depth * 16}px`;
        const key = row ? row.key : null;
        const open = expanded.has(key);
        if (!q && index.children.has(key)) {
          const arrow = button(open ? "▾" : "▸", () => {
            if (open) expanded.delete(key);
            else expanded.add(key);
            draw();
          });
          arrow.setAttribute("aria-label", `${open ? "收起 " : "展开 "}${row ? row.name : rootLabel}`);
          arrow.setAttribute("aria-expanded", String(open));
          div.append(arrow);
        } else if (!q) {
          div.append(document.createElement("span"));
        }
        const select = button(row ? (q ? row.path : row.name) : rootLabel, () => {
          current = row;
          if (els.picker) els.picker.open = false;
          if (els.search) els.search.value = "";
          update();
          draw();
          if (opts.onSelect) opts.onSelect(state());
        });
        select.title = row ? row.path : rootLabel;
        select.setAttribute("aria-pressed", String(current === row));
        div.append(select);
        els.tree.append(div);
        if (!q && open) for (const sub of index.children.get(key) || []) line(sub, depth + 1);
      }
      if (!q) line(null, 0);
      const list = q
        ? rows.filter(row => row.path.toLowerCase().includes(q))
        : (index.children.get("") || []);
      for (const row of list) line(row, 0);
      if (!els.tree.children.length) els.tree.textContent = "没有匹配的分类";
    }

    function setup(nextRows) {
      index = normalize(nextRows);
      rows = index.rows;
      expanded.clear();
      if (current && current.key) current = index.byKey.get(current.key) || null;
      draw();
    }

    async function load() {
      const seq = ++loadSeq;
      loading = true;
      loaded = false;
      loadError = "";
      if (els.tree) els.tree.textContent = "正在读取 Zotero 分类…";
      if (els.desktopNote) els.desktopNote.textContent = "";
      update();
      try {
        const result = await opts.loadCollections();
        if (seq !== loadSeq) return null;
        if (!result || !Array.isArray(result.collections)) throw new Error("invalid collections");
        setup(result.collections);
        loaded = true;
        loading = false;
        if (els.desktopNote && result.desktop && result.desktop.message) {
          els.desktopNote.textContent = result.desktop.message;
        }
        if (opts.onLoaded) opts.onLoaded(result, api);
        if (seq !== loadSeq) return null;
        draw();
        update();
        return result;
      } catch (error) {
        if (seq !== loadSeq) return null;
        loading = false;
        loaded = false;
        loadError = "读取分类失败，请检查连接和读取权限。";
        if (els.tree) {
          els.tree.textContent = loadError;
          const retry = button("重试", () => load());
          els.tree.append(retry);
        }
        update();
        if (opts.onError) opts.onError(error);
        return null;
      }
    }

    function selectKey(key) {
      if (key === "" || key === null || key === undefined) {
        current = null;
        update();
        draw();
        return true;
      }
      const row = index.byKey.get(String(key));
      if (!row) return false;
      current = row;
      update();
      draw();
      return true;
    }

    function findChildren(parentKey, name) {
      return rows.filter(row => row.parent === String(parentKey || "") && row.name === name);
    }

    function setNewChild(parentKey, name) {
      const parent = parentKey ? index.byKey.get(String(parentKey)) : null;
      current = parent || null;
      if (els.child) {
        els.child.hidden = false;
        els.child.value = String(name || "");
      }
      if (els.picker) els.picker.open = false;
      update();
      draw();
    }

    function read() {
      if (childVisible() && !newName()) throw new Error("请输入新分类名称");
      if (current || childVisible()) {
        return {
          collection_key: current ? current.key : "",
          new_collection: childVisible() ? newName() : "",
        };
      }
      return emptyTarget === "library"
        ? {collection_key: "", new_collection: ""}
        : {};
    }

    function destroy() {
      loadSeq++;
    }

    if (els.addChild) {
      els.addChild.onclick = () => {
        if (!els.child) return;
        els.child.hidden = !els.child.hidden;
        if (els.picker) els.picker.open = false;
        update();
        if (opts.onAddChild) opts.onAddChild(state(), !els.child.hidden);
        if (!els.child.hidden) els.child.focus();
      };
    }
    if (els.child) els.child.oninput = update;
    if (els.search) els.search.oninput = draw;
    if (els.picker) {
      els.picker.ontoggle = () => {
        if (els.picker.open && els.search) els.search.focus();
      };
    }

    const api = {
      load,
      update,
      draw,
      read,
      selectKey,
      findChildren,
      setNewChild,
      getState: state,
      getRows: () => rows,
      isLoaded: () => loaded,
      destroy,
    };
    update();
    draw();
    return api;
  }

  return {create, normalize};
})();
