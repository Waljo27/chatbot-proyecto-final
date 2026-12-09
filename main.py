ahora = datetime.now(timezone.utc).isoformat()
    session.add(Mensaje(rol="usuario", texto=mensaje.texto, fecha=ahora, conversacion_id=mensaje.conversacion_id, usuario_id=usuario.id))
    session.flush()
    historial = session.exec(select(Mensaje).where(Mensaje.conversacion_id == mensaje.conversacion_id).order_by(Mensaje.id)).all()
    steps = [
        {
            "type": "user_input" if m.rol == "usuario" else "model_output",
            "content": [{"type": "text", "text": f"[Imagen generada a partir de: {m.texto}]" if m.tipo == "imagen" else m.texto}],
        }
        for m in historial
    ]
    inferencia = client.interactions.create(
        model="gemini-3.5-flash-lite",
        input=steps,
        system_instruction=(
            "Eres un asistente de chat solo de texto. No tienes herramientas ni puedes generar imagenes "
            "ni emitir llamadas a funciones. Si el usuario pide una imagen, dile que escriba la descripcion "
            "en el cuadro de texto y pulse el boton 'Imagen' (junto a Enviar). Responde siempre en texto normal."
        ),
    )
    ahora = datetime.now(timezone.utc).isoformat()
    respuesta = Mensaje(rol="bot", texto=inferencia.output_text, fecha=ahora, conversacion_id=mensaje.conversacion_id, usuario_id=usuario.id)
    session.add(respuesta)
    session.commit()
    session.refresh(respuesta)
    return {"Respuesta": inferencia.output_text }

IMAGENES_DIR = Path("imagenes")
MODELO_IMAGEN = "gemini-nano-banana-2.1"
MAX_IMAGENES_DIA = 20
EXTENSIONES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}

@app.post("/imagen")
def generar_imagen(entrada: MensajeEntrada, session: SessionDep, usuario: UsuarioDep):
    conversacion_del_usuario(session, entrada.conversacion_id, usuario)
    prompt = entrada.texto.strip()
    if not prompt:
        raise HTTPException(status_code=422, detail="Describe la imagen que quieres generar")

    desde = datetime.fromtimestamp(time.time() - 86400, timezone.utc).isoformat()
    recientes = session.exec(
        select(Mensaje).where(
            Mensaje.usuario_id == usuario.id, Mensaje.tipo == "imagen", Mensaje.fecha >= desde
        )
    ).all()
    if len(recientes) >= MAX_IMAGENES_DIA:
        raise HTTPException(status_code=429, detail=f"Limite de {MAX_IMAGENES_DIA} imagenes por dia alcanzado")

    try:
        inferencia = client.interactions.create(model=MODELO_IMAGEN, input=prompt)
        imagen = inferencia.output_image
    except Exception:
        raise HTTPException(status_code=502, detail="El servicio de imagenes fallo, intenta de nuevo")
    if imagen is None or not imagen.data:
        raise HTTPException(status_code=422, detail="El modelo no genero una imagen (puede haber sido bloqueada por seguridad). Prueba otra descripcion.")

    ext = EXTENSIONES.get(getattr(imagen, "mime_type", None) or "image/png", "png")
    carpeta = IMAGENES_DIR / str(usuario.id)
    carpeta.mkdir(parents=True, exist_ok=True)
    ruta = carpeta / f"{uuid.uuid4().hex}.{ext}"
    ruta.write_bytes(base64.b64decode(imagen.data))

    ahora = datetime.now(timezone.utc).isoformat()
    session.add(Mensaje(rol="usuario", texto=f"/imagen {prompt}", fecha=ahora,
                        conversacion_id=entrada.conversacion_id, usuario_id=usuario.id))
    session.flush()
    respuesta = Mensaje(rol="bot", texto=prompt, fecha=ahora, conversacion_id=entrada.conversacion_id,
                        usuario_id=usuario.id, tipo="imagen", imagen_path=str(ruta))
    session.add(respuesta)
    session.commit()
    session.refresh(respuesta)
    return {"mensaje_id": respuesta.id}

@app.get("/imagenes/{mensaje_id}")
def obtener_imagen(mensaje_id: int, session: SessionDep, usuario: UsuarioDep):
    m = session.get(Mensaje, mensaje_id)
    if not m or m.usuario_id != usuario.id or m.tipo != "imagen" or not m.imagen_path:
        raise HTTPException(status_code=404, detail="Imagen no encontrada")
    ruta = Path(m.imagen_path)
    if not ruta.is_file():
        raise HTTPException(status_code=404, detail="Archivo no encontrado")
    return FileResponse(ruta)

@app.get("/mensajes/")
def leer_mensajes(
    session: SessionDep,
    usuario: UsuarioDep,
    offset: int = 0,
    limit: Annotated[int, Query(le=100)] = 10,
) -> list[Mensaje]:
    mensajes = session.exec(select(Mensaje).where(Mensaje.usuario_id == usuario.id).offset(offset).limit(limit)).all()
    return mensajes

@app.get("/conversaciones/{conversacion_id}/mensajes")
def mensajes_conversacion(conversacion_id: int, session: SessionDep, usuario: UsuarioDep):
    conversacion_del_usuario(session, conversacion_id, usuario)
    return session.exec(
        select(Mensaje).where(Mensaje.conversacion_id == conversacion_id)
        ).all()

@app.patch("/conversaciones")
def update_conversacion_name(conversacion_name: ConversacionName, session: SessionDep, usuario: UsuarioDep):
    conversacion_db = conversacion_del_usuario(session, conversacion_name.conversacion_id, usuario)
    conversacion = Conversacion(id=conversacion_name.conversacion_id,nombre_conversacion=conversacion_name.conversacion_name)
    conversacion_data = conversacion.model_dump(exclude_unset=True)
    conversacion_db.sqlmodel_update(conversacion_data)
    session.add(conversacion_db)
    session.commit()
    session.refresh(conversacion_db)
    return conversacion_db

@app.delete("/conversaciones/{conversacion_id}")
def eliminar_conversacion(conversacion_id: int, session: SessionDep, usuario: UsuarioDep):
    conversacion = conversacion_del_usuario(session, conversacion_id, usuario)
    mensajes = session.exec(
        select(Mensaje).where(Mensaje.conversacion_id == conversacion_id)
    ).all()
    for m in mensajes:
        if m.tipo == "imagen" and m.imagen_path:
            Path(m.imagen_path).unlink(missing_ok=True)
        session.delete(m)
    # En PostgreSQL las llaves foraneas exigen eliminar los mensajes antes que la conversacion
    session.flush()
    session.delete(conversacion)
    session.commit()
    return {"ok": True, "mensajes_eliminados": len(mensajes)}
