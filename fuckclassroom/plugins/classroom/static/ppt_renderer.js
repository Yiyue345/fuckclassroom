(() => {
  const D = document;
  const XML = (source) => new DOMParser().parseFromString(source, "application/xml");
  const all = (node, localName) => [...node.getElementsByTagName("*")].filter((item) => item.localName === localName);
  const one = (node, localName) => all(node, localName)[0];
  const num = (value, fallback = 0) => (Number.isFinite(+value) ? +value : fallback);

  const norm = (path) => {
    const output = [];
    for (const part of String(path || "").replace(/^\/+/, "").split("/")) {
      if (!part || part === ".") continue;
      if (part === "..") output.pop();
      else output.push(part);
    }
    return output.join("/");
  };

  const resolve = (base, target) => {
    if (target?.startsWith("/")) return norm(target);
    const parts = norm(base).split("/");
    parts.pop();
    return norm([...parts, ...String(target || "").split("/")].join("/"));
  };

  const relPath = (path) => {
    const parts = norm(path).split("/");
    const name = parts.pop();
    return [...parts, "_rels", `${name}.rels`].join("/");
  };

  class Zip {
    constructor(buffer) {
      this.buffer = buffer;
      this.view = new DataView(buffer);
      this.entries = new Map();
      let position = this.view.byteLength - 22;
      const minimum = Math.max(0, position - 0xffff);
      let endDirectory = -1;
      for (; position >= minimum; position -= 1) {
        if (this.view.getUint32(position, true) === 0x06054b50) {
          endDirectory = position;
          break;
        }
      }
      if (endDirectory < 0) throw new Error("不是有效的 PPTX 文件");

      const count = this.view.getUint16(endDirectory + 10, true);
      let offset = this.view.getUint32(endDirectory + 16, true);
      for (let index = 0; index < count; index += 1) {
        if (this.view.getUint32(offset, true) !== 0x02014b50) throw new Error("PPTX ZIP 目录损坏");
        const method = this.view.getUint16(offset + 10, true);
        const compressedSize = this.view.getUint32(offset + 20, true);
        const nameLength = this.view.getUint16(offset + 28, true);
        const extraLength = this.view.getUint16(offset + 30, true);
        const commentLength = this.view.getUint16(offset + 32, true);
        const localOffset = this.view.getUint32(offset + 42, true);
        const name = norm(new TextDecoder().decode(new Uint8Array(buffer, offset + 46, nameLength)));
        this.entries.set(name, { method, compressedSize, localOffset });
        offset += 46 + nameLength + extraLength + commentLength;
      }
    }

    has(path) {
      return this.entries.has(norm(path));
    }

    async bytes(path) {
      const entry = this.entries.get(norm(path));
      if (!entry) throw new Error(`PPTX 缺少 ${path}`);
      const nameLength = this.view.getUint16(entry.localOffset + 26, true);
      const extraLength = this.view.getUint16(entry.localOffset + 28, true);
      const dataOffset = entry.localOffset + 30 + nameLength + extraLength;
      const data = new Uint8Array(this.buffer, dataOffset, entry.compressedSize);
      if (entry.method === 0) return data.slice();
      if (entry.method !== 8 || !window.DecompressionStream) {
        throw new Error("当前浏览器不支持 PPTX 解压，请下载原文件查看");
      }
      const stream = new Blob([data]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
      return new Uint8Array(await new Response(stream).arrayBuffer());
    }

    async text(path) {
      return new TextDecoder().decode(await this.bytes(path));
    }
  }

  async function relationships(zip, source) {
    const path = relPath(source);
    const map = new Map();
    if (!zip.has(path)) return map;
    for (const relationship of all(XML(await zip.text(path)), "Relationship")) {
      if ((relationship.getAttribute("TargetMode") || "").toLowerCase() === "external") continue;
      map.set(relationship.getAttribute("Id"), resolve(source, relationship.getAttribute("Target")));
    }
    return map;
  }

  const relationshipId = (node) => node?.getAttributeNS(
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "id",
  ) || node?.getAttribute("r:id");

  const embedId = (node) => node?.getAttributeNS(
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "embed",
  ) || node?.getAttribute("r:embed");

  function shapeBox(node) {
    const transform = one(node, "xfrm");
    const offset = transform && one(transform, "off");
    const extent = transform && one(transform, "ext");
    if (!offset || !extent) return null;
    const width = num(extent.getAttribute("cx"));
    const height = num(extent.getAttribute("cy"));
    return width && height ? {
      x: num(offset.getAttribute("x")),
      y: num(offset.getAttribute("y")),
      width,
      height,
    } : null;
  }

  function shapeColor(node) {
    const value = one(node, "srgbClr")?.getAttribute("val");
    return value && /^[0-9a-f]{6}$/i.test(value) ? `#${value}` : null;
  }

  function imageMime(path) {
    const extension = (path.split(".").pop() || "").toLowerCase();
    return ({
      png: "image/png",
      jpg: "image/jpeg",
      jpeg: "image/jpeg",
      gif: "image/gif",
      webp: "image/webp",
      svg: "image/svg+xml",
    })[extension] || "application/octet-stream";
  }

  function dataUrl(bytes, type) {
    let binary = "";
    for (let index = 0; index < bytes.length; index += 32768) {
      binary += String.fromCharCode(...bytes.subarray(index, index + 32768));
    }
    return `data:${type};base64,${btoa(binary)}`;
  }

  function drawText(svg, shape, box) {
    const textBody = one(shape, "txBody");
    if (!textBody) return;
    const foreignObject = D.createElementNS("http://www.w3.org/2000/svg", "foreignObject");
    foreignObject.setAttribute("x", box.x);
    foreignObject.setAttribute("y", box.y);
    foreignObject.setAttribute("width", box.width);
    foreignObject.setAttribute("height", box.height);

    const wrapper = D.createElement("div");
    wrapper.setAttribute("xmlns", "http://www.w3.org/1999/xhtml");
    wrapper.className = "ppt-text-box";
    for (const paragraph of all(textBody, "p")) {
      const paragraphElement = D.createElement("p");
      const alignment = one(paragraph, "pPr")?.getAttribute("algn");
      paragraphElement.style.textAlign = alignment === "ctr" ? "center" : alignment === "r" ? "right" : "left";
      const runs = all(paragraph, "r");
      if (runs.length) {
        for (const run of runs) {
          const span = D.createElement("span");
          const runProperties = one(run, "rPr");
          span.textContent = all(run, "t").map((text) => text.textContent || "").join("");
          span.style.fontSize = `${Math.max(900, num(runProperties?.getAttribute("sz"), 1800)) * 127}px`;
          if (runProperties?.getAttribute("b") === "1") span.style.fontWeight = "700";
          if (runProperties?.getAttribute("i") === "1") span.style.fontStyle = "italic";
          const color = runProperties && shapeColor(runProperties);
          if (color) span.style.color = color;
          paragraphElement.append(span);
        }
      } else {
        paragraphElement.textContent = all(paragraph, "t").map((text) => text.textContent || "").join("");
      }
      if (paragraphElement.textContent) wrapper.append(paragraphElement);
    }
    if (wrapper.childNodes.length) {
      foreignObject.append(wrapper);
      svg.append(foreignObject);
    }
  }

  async function renderSlide(zip, path, width, height) {
    const document = XML(await zip.text(path));
    const relationshipMap = await relationships(zip, path);
    const svg = D.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.classList.add("ppt-slide-svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);

    const background = D.createElementNS("http://www.w3.org/2000/svg", "rect");
    background.setAttribute("x", 0);
    background.setAttribute("y", 0);
    background.setAttribute("width", width);
    background.setAttribute("height", height);
    background.setAttribute("fill", "#fff");
    svg.append(background);

    const tree = one(document, "spTree") || document.documentElement;
    for (const node of [...tree.children]) {
      const box = shapeBox(node);
      if (!box) continue;
      if (node.localName === "sp") {
        const color = shapeColor(one(node, "spPr") || node);
        if (color) {
          const rectangle = D.createElementNS("http://www.w3.org/2000/svg", "rect");
          rectangle.setAttribute("x", box.x);
          rectangle.setAttribute("y", box.y);
          rectangle.setAttribute("width", box.width);
          rectangle.setAttribute("height", box.height);
          rectangle.setAttribute("fill", color);
          svg.append(rectangle);
        }
        drawText(svg, node, box);
      } else if (node.localName === "pic") {
        const mediaPath = relationshipMap.get(embedId(one(node, "blip")));
        if (mediaPath && zip.has(mediaPath)) {
          const image = D.createElementNS("http://www.w3.org/2000/svg", "image");
          image.setAttribute("x", box.x);
          image.setAttribute("y", box.y);
          image.setAttribute("width", box.width);
          image.setAttribute("height", box.height);
          image.setAttribute("href", dataUrl(await zip.bytes(mediaPath), imageMime(mediaPath)));
          svg.append(image);
        }
      }
    }
    return svg;
  }

  async function parsePpt(buffer) {
    const zip = new Zip(buffer);
    const presentationPath = "ppt/presentation.xml";
    const document = XML(await zip.text(presentationPath));
    const relationshipMap = await relationships(zip, presentationPath);
    const size = one(document, "sldSz");
    const width = num(size?.getAttribute("cx"), 12192000);
    const height = num(size?.getAttribute("cy"), 6858000);
    let paths = all(document, "sldId").map((node) => relationshipMap.get(relationshipId(node))).filter(Boolean);
    if (!paths.length) {
      paths = [...zip.entries.keys()]
        .filter((path) => /^ppt\/slides\/slide\d+\.xml$/.test(path))
        .sort((left, right) => num(left.match(/slide(\d+)/)?.[1]) - num(right.match(/slide(\d+)/)?.[1]));
    }
    if (!paths.length) throw new Error("课件中没有幻灯片");
    const slides = [];
    for (const path of paths) slides.push(await renderSlide(zip, path, width, height));
    return slides;
  }

  window.parseClassroomPpt = parsePpt;
})();
