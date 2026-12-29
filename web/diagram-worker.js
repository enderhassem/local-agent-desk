"use strict";
importScripts("/vendor/mermaid.min.js");
mermaid.initialize({
  startOnLoad:false, securityLevel:"stricter", htmlLabels:false,
  theme:"base", themeVariables:{
    primaryColor:"#edf4ff", primaryTextColor:"#162949", primaryBorderColor:"#6694e8",
    lineColor:"#587296", secondaryColor:"#e0f5ed", tertiaryColor:"#f7f8fc"
  }
});
self.onmessage = async ({data}) => {
  try {
    const {svg,width}=await mermaid.render("diagram",data);
    self.postMessage({svg,width});
  } catch {
    self.postMessage(null);
  }
};
