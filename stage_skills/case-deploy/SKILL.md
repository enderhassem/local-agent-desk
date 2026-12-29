---
name: case-deploy
description: Verificar la entrega del cambio en el entorno correspondiente.
---

## Deploy
- Rastrea el commit integrado hasta el artefacto y la ejecución de despliegue. Verifica versión efectiva, entorno, hora UTC y estado del rollout.
- Identifica diferencias con la versión esperada, fallos de CI y señales de reversión. Distingue el éxito del pipeline del estado real del servicio.
- Indica qué validación funcional sigue pendiente y dónde consultar su evidencia.
