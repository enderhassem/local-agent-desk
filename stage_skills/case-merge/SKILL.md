---
name: case-merge
description: Comprobar si un cambio está listo para integrarse o ya se integró.
---

## Merge
- Consulta el PR y comprueba la rama de destino, el HEAD actual y el revisado, los checks requeridos, conflictos, aprobaciones y conversaciones pendientes.
- Si se integró, identifica el commit resultante, la rama y la hora UTC. Si falta una condición, señala el bloqueo y quién puede resolverlo.
- Devuelve evidencia y enlaces. Mantén por separado el estado del despliegue y la recuperación.
