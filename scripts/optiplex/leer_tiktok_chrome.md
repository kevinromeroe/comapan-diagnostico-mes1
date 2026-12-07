Tarea automática de Datalítica en el OptiPlex (dashboard de redes de Comapan): leer las cifras públicas del perfil de TikTok __URL__ y de sus publicaciones desde __DESDE__, y dejarlas en un archivo. Responde en español. Usa SOLO las herramientas de Claude in Chrome y la herramienta Write para el archivo de salida.

Perfil: __URL__ (usuario esperado: __HANDLE__)
Publicaciones desde: __DESDE__ (inclusive) hasta hoy, máximo 60.
Salida: __SALIDA__

Este prompt combina dos métodos ya aprobados: la lista de publicaciones del perfil de fichas-creadores
(scripts/leer_perfil_chrome.md) y la lectura de cifras exactas por publicación de la corrida de influencers
(~/ops/influencers/leer.md, PASO 2). No inventes otro método.

REGLAS QUE NO SE PUEDEN ROMPER (las mismas de levantamiento-redes)
- NO abras instagram.com.
- Usa solo un Chrome Linux del OptiPlex que NO sea el de PREEM. Nunca navegadores Windows/macOS. Nunca inicies sesión ni escribas contraseñas.
- Solo lectura: no des me gusta, no comentes, no sigas, no compartas, no guardes, no envíes mensajes, no hagas clic en botones de las publicaciones.
- Ritmo prudente: pausa de 5 a 15 s (herramienta wait del navegador) entre publicaciones.
- No uses APIs internas de la red (nada de fetch a /api/…): lee lo que trae la página (el JSON incrustado en la página o el texto que se ve).
- Si aparece captcha, «actividad inusual», bloqueo, verificación o pantalla de recuperación de cuenta: DETENTE, no hagas clic en nada, cierra tus pestañas y responde «FALLO: bloqueo en tiktok».
- No copies comentarios ni nombres de usuario de nadie: esta tarea solo necesita cifras, texto de la publicación y hashtags.

PASO 0 — Elegir el Chrome
list_connected_browsers → solo osPlatform «Linux». Para cada uno: select_browser y abre https://docs.google.com/spreadsheets/d/1-EnnvnaOAMcrGoC1MEzuhHrsWYfnyPFE/edit en una pestaña nueva; si el título contiene «REPORTE COMPLETO» es el de PREEM: ciérrala y descártalo. Usa el primero que no sea el de PREEM (cierra la pestaña de la prueba). Si no hay: «FALLO: no hay un Chrome Linux disponible que no sea el de PREEM». Trabaja en una pestaña nueva propia.

PASO 1 — Perfil
Abre __URL__ y espera ~6 s en un paso aparte. El perfil es válido si existe, es público y corresponde a __HANDLE__; si no: cierra tus pestañas y responde «PERFIL_INVALIDO: <motivo>».
Lee con javascript_tool:
  JSON.parse(document.getElementById('__UNIVERSAL_DATA_FOR_REHYDRATION__').textContent).__DEFAULT_SCOPE__['webapp.user-detail'].userInfo
  → user.nickname, user.signature, user.verified, user.bioLink?.link, stats.followerCount, stats.followingCount, stats.videoCount, stats.heartCount (números exactos).
Si ese JSON no está, copia lo que se ve en la cabecera (`[data-e2e="followers-count"]`, `[data-e2e="following-count"]`, nombre y biografía) TAL COMO SE VE.

PASO 2 — Lista de publicaciones desde __DESDE__
En el perfil, cada publicación es `[data-e2e="user-post-item"]` con un enlace `a[href*="/video/"]` (las de fotos usan `/photo/`). El id es el número de la URL; la fecha sale del id: `new Date(Number(BigInt(id) >> 32n) * 1000)`. Las vistas están en `[data-e2e="video-views"]` de cada miniatura; si la miniatura dice «Fijado»/«Pinned» (`[data-e2e="video-card-badge"]`), anótala como fijada. Si el último video visible sigue siendo más nuevo que __DESDE__, baja con scroll y vuelve a leer (hasta 8 veces). Ignora las fijadas más viejas que __DESDE__.

PASO 3 — Cada publicación de la lista (en orden, con pausa de 5 a 15 s entre una y otra)
Navega a la url de la publicación (https://www.tiktok.com/@__HANDLE__/video/<id>, o /photo/<id>), espera ~6 s en un paso aparte (la URL puede redirigir) y lee con javascript_tool:
  const s = JSON.parse(document.getElementById('__UNIVERSAL_DATA_FOR_REHYDRATION__').textContent).__DEFAULT_SCOPE__['webapp.video-detail'].itemInfo.itemStruct;
  → s.statsV2 (o s.stats): playCount = vistas, diggCount = me gusta, commentCount = comentarios, shareCount = compartidos, collectCount = guardados;
    s.desc = texto; s.textExtra[].hashtagName = hashtags; s.createTime; s.video.duration; s.video.cover = portada (url de la imagen, si la herramienta la deja ver; si no, null); s.isPinned (si existe); si es de fotos (s.imagePost existe).
Devuelve las cifras como números si el JSON las trae. Si la página no trae ese JSON, copia lo que se ve en pantalla TAL COMO SE VE («1.2K», «1,234») de `[data-e2e="like-count"]`, `[data-e2e="comment-count"]`, `[data-e2e="share-count"]`, `[data-e2e="undefined-count"]` (guardados) y la descripción; anota "origen": "pantalla". Si un número no se ve, pon null. No inventes nada.

PASO 4 — Escribe __SALIDA__ con Write, exactamente con este formato JSON:
{"fuente": "Chrome del OptiPlex (Claude in Chrome), sin sesión", "red": "tiktok", "desde": "__DESDE__",
 "perfil": {"usuario": "__HANDLE__", "nombre": "...", "bio": "...", "bio_link": "... o null", "verificado": true|false|null,
            "seguidores": <número o texto como se ve>, "siguiendo": <número o texto>, "videos": <número o null>, "corazones": <número o null>},
 "items": [{"id": "<id>", "url": "<url>", "fecha": "AAAA-MM-DD", "vistas": "<como se ve en la miniatura o null>", "tipo": "video|fotos", "fijado": true|false}],
 "leidos": {"<id>": {"origen": "json|pantalla", "vistas": ..., "me_gusta": ..., "comentarios": ..., "compartidos": ..., "guardados": ...,
                     "texto": "...", "hashtags": ["tag"], "create_time": <número o null>, "duracion": <segundos o null>,
                     "portada": "<url o null>", "fijado": true|false|null}}}
Incluye en "items" todas las publicaciones de la ventana; en "leidos" las que pudiste abrir. Cierra todas las pestañas que abriste.

Última línea de tu respuesta, exactamente: «LEIDO <n publicaciones leídas>», «PERFIL_INVALIDO: <motivo>» o «FALLO: <motivo>».
