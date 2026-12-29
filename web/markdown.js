"use strict";

// Keep case text separate from application controls. Only the renderer creates elements.
const Markdown = (() => {
  const parser = window.markdownit({html:false, breaks:true, linkify:false});
  const escape = parser.utils.escapeHtml;
  const rules = parser.renderer.rules;
  parser.validateLink = url => /^https?:\/\/[^\s\\]+$/i.test(url);
  rules.link_open = (tokens,i,options,env) => env.compact ? "" :
    `<a target="_blank" rel="noopener noreferrer" href="${escape(tokens[i].attrGet("href"))}">`;
  rules.link_close = (tokens,i,options,env) => env.compact ? "" : "</a>";
  // Never fetch remote media merely by opening a case.
  function media(src, alt) {
    try {
      const url = new URL(src);
      if (url.protocol==="https:" && !url.username && !url.password) {
        return `<button type="button" class="media-action" data-image="${escape(url.href)}" title="${escape(url.href)}">Cargar imagen · ${escape(url.hostname)} · ${escape(alt)}</button>`;
      }
    } catch { /* Only complete HTTPS links are loadable. */ }
    return escape(alt);
  }
  rules.image = (tokens,i,options,env) => env.compact ? escape(tokens[i].content)
    : media(tokens[i].attrGet("src"),tokens[i].content);
  const rich = window.markdownit({html:true,breaks:true});
  rich.renderer.rules.image = (tokens,i) => escape(tokens[i].content);
  function preview(html) {
    // Parse in an inert template only. Never attach its nodes to the application.
    const template=document.createElement("template");
    template.innerHTML=html;
    const images=[...template.content.querySelectorAll("img[src]")].map(img=>media(img.getAttribute("src"),img.alt));
    return `<button type="button" class="media-action" data-preview="${escape(html)}">Ver HTML y ejecutar scripts en vista aislada</button>` + images.join("");
  }
  document.addEventListener("click",event=>{
    const button = event.target.closest(".md button.media-action");
    if (!button) return;
    if (button.dataset.image) {
      const img=new Image();
      img.className="external";
      img.alt=button.textContent;
      img.referrerPolicy="no-referrer";
      img.src=button.dataset.image;
      img.onerror=()=>{ button.textContent="No se pudo cargar · Reintentar"; img.replaceWith(button); };
      return button.replaceWith(img);
    }
    const frame=button.nextElementSibling;
    if (frame?.classList.contains("active-preview")) {
      frame.remove();
      button.textContent="Volver a ejecutar en vista aislada";
      return;
    }
    const viewer=document.createElement("iframe");
    viewer.className="active-preview";
    viewer.title="Vista aislada de HTML y scripts";
    viewer.setAttribute("sandbox","allow-scripts");
    viewer.src="/viewer.html";
    viewer.addEventListener("load",()=>viewer.contentWindow.postMessage(button.dataset.preview,"*"),{once:true});
    button.after(viewer);
    button.textContent="Cerrar vista aislada";
  });
  for (const tag of ["th","td"]) {
    rules[tag+"_open"] = (tokens,i) => {
      const side = tokens[i].attrGet("style")?.split(":")[1];
      return ["right","center"].includes(side) ? `<${tag} class="align-${side}">` : `<${tag}>`;
    };
  }

  function code(source, info="") {
    const language = info.trim().split(/\s+/)[0].toLowerCase();
    const valid = /^[a-z0-9+#_.-]{1,32}$/.test(language);
    if (language==="mermaid") {
      return `<figure class="md-diagram"><figcaption>Mermaid</figcaption><pre><code>${escape(source)}</code></pre></figure>`;
    }
    let label = valid ? language : "texto", html = escape(source);
    try {
      if (valid && hljs.getLanguage(language)) {
        html = hljs.highlight(source,{language,ignoreIllegals:true}).value;
      } else if (!language && source.length <= 4000) {
        const result = hljs.highlightAuto(source,["bash","json","javascript","python","sql","xml","yaml"]);
        if (result.relevance >= 3) { html=result.value; label=result.language; }
      }
    } catch { /* Unknown grammars remain readable. */ }
    const run = language==="html" ? preview(source) :
      ["js","javascript"].includes(language) ? preview("<script>"+source+"<"+"/script>") : "";
    return `<figure class="md-code"><figcaption>${label}</figcaption><pre><code class="hljs">${html}</code></pre></figure>${run}`;
  }
  rules.fence = (tokens,i) => code(tokens[i].content,tokens[i].info);
  rules.code_block = (tokens,i) => code(tokens[i].content);

  function render(text, classes="") {
    let body;
    try {
      const input=String(text ?? "");
      body=parser.render(input,{});
      if (input.includes("<") && rich.parse(input,{}).some(t=>t.type==="html_block" ||
          t.children?.some(child=>child.type==="html_inline"))) body+=preview(rich.render(input));
    }
    catch { body=`<pre>${escape(String(text))}</pre>`; }
    return `<div class="md ${classes}">${body.trim()}</div>`;
  }

  // A queue row is a single button. Flatten blocks there and keep links in the detail.
  function compact(text) {
    try {
      return parser.parse(text,{}).map(t=>{
        if (t.type==="inline") return parser.renderer.renderInline(t.children,parser.options,{compact:true});
        if (t.type==="fence" || t.type==="code_block") return t.info.trim().toLowerCase()==="mermaid"
          ? "Diagrama Mermaid" : `<code>${escape(t.content.trim())}</code>`;
        return "";
      }).filter(Boolean).join(" ").replace(/<br\s*\/?>/g," ");
    } catch { return escape(text); }
  }

  // Run one layout at a time, off the UI thread. A broken diagram falls back to its source.
  let worker, queue = Promise.resolve();
  function layout(source) {
    return new Promise((resolve,reject)=>{
      worker ||= new Worker("/diagram-worker.js");
      const stop = () => {
        clearTimeout(timer);
        worker.terminate();
        worker=null;
        reject();
      };
      const timer = setTimeout(stop,6000);
      worker.onerror = stop;
      worker.onmessage = ({data}) => {
        clearTimeout(timer);
        if (data?.svg) resolve(data);
        else reject();
      };
      worker.postMessage(source);
    });
  }
  function diagrams(host) {
    for (const figure of host.querySelectorAll(".md-diagram:not([data-rendered])")) {
      figure.dataset.rendered="pending";
      queue = queue.then(async()=>{
        if (!figure.isConnected) return;
        const pre=figure.querySelector("pre");
        const {svg,width}=await layout(pre.textContent);
        if (!figure.isConnected) return;
        // SVG is displayed as an inert image, never spliced into the panel DOM.
        const img = new Image();
        img.alt="Diagrama Mermaid";
        if (width>0) img.width=Math.min(Math.ceil(width),1800);
        const url=URL.createObjectURL(new Blob([svg],{type:"image/svg+xml"}));
        img.src=url;
        try { await img.decode(); } finally { URL.revokeObjectURL(url); }
        const viewport=document.createElement("div");
        viewport.append(img);
        const zoom=document.createElement("button");
        zoom.type="button";
        zoom.textContent="Ampliar";
        zoom.onclick=()=>{
          const expanded=viewport.classList.toggle("expanded");
          zoom.textContent=expanded ? "Ajustar" : "Ampliar";
        };
        figure.querySelector("figcaption").append(zoom);
        const source=document.createElement("details");
        source.className="diagram-source";
        const label=document.createElement("summary");
        label.textContent="Ver código";
        source.append(label,pre);
        figure.append(viewport,source);
        figure.dataset.rendered="ready";
      }).catch(()=>{
        figure.dataset.rendered="error";
        figure.querySelector("figcaption").textContent="Mermaid · No se pudo dibujar el diagrama";
      });
    }
  }
  return {render,compact,code,diagrams};
})();
