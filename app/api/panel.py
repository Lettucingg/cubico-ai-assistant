from app.services.delivery_completion import token_entrega, confirmar_entrega, listar_entregas
import asyncio
import json
import logging
import re
import secrets
import shutil
import traceback
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Literal

import httpx
from sqlalchemy.exc import SQLAlchemyError
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from app.core.config import settings
from app.db.session_store import (
    listar_todas_sesiones,
    obtener_o_crear_sesion,
    obtener_sesion_existente,
    obtener_uso_por_telefono,
    obtener_resumen_uso,
    actualizar_sesion,
    agregar_al_historial,
    eliminar_suscripcion_push,
    guardar_suscripcion_push,
    listar_oportunidades_comerciales,
    actualizar_oportunidad_comercial,
)
from app.services import panel_profile, notification_preferences, payment_receipts, contact_messages
from app.services.attention_context import attention_context
from app.services.panel_send_once import envio_unico
from app.services.push_notifications import push_configurado
from app.services.daily_reports import listar_informes, usuarios_informes
from app.services.alert_archive import listar_archivadas, archivar_alerta, restaurar_alerta
from app.tools.clientes import obtener_nombre_completo_cliente
from app.tools.comprobantes import descargar_imagen_de_whatsapp
from app.services.image_archive import image_mime
from app.services.delivery_cases import obtener_ficha, guardar_ficha, coordinar_ficha
from app.services.driver_route import construir_ruta, guardar_plan, validar_filtros
from app.services.delivery_cases import hoy as hoy_domicilios
from app.tools.paquetes import consultar_paquetes_por_codigo
from app.tools.transcripcion import descargar_audio_de_whatsapp
from app.tools.facturas import (
    consultar_facturas_por_codigo,
    registrar_pago_factura_desde_panel,
    registrar_pago_distribuido_desde_panel,
)
from app.ai.orchestrator import (
    contexto_plantilla_propuesta,
    contexto_plantilla_saludo,
    redactar_respuesta_de_asesor,
)
from app.api.whatsapp import (
    enviar_audio_whatsapp,
    enviar_ubicacion_whatsapp,
    enviar_mensaje_whatsapp,
    enviar_documento_whatsapp,
    enviar_imagen_whatsapp,
    enviar_plantilla_whatsapp,
    enviar_respuesta_natural,
    extraer_id_mensaje_meta,
    subir_audio_whatsapp,
    subir_media_whatsapp,
)

router = APIRouter(prefix="/panel", tags=["panel"])
logger = logging.getLogger(__name__)

security = HTTPBasic()

# Usuarios del panel: se cargan desde la variable de entorno
# PANEL_USUARIOS_JSON (un objeto JSON usuario -> contraseña). Nunca
# hardcodear usuarios/contraseñas reales aquí en el código.
USUARIOS_PANEL: dict[str, str] = json.loads(settings.PANEL_USUARIOS_JSON)


class SuscripcionPushPayload(BaseModel):
    endpoint: str
    keys: dict[str, str]


class ArchivarAlertaPayload(BaseModel):
    clave: str = Field(min_length=1, max_length=2000)
    titulo: str = Field(min_length=1, max_length=300)
    descripcion: str = Field(default="", max_length=500)
    motivo: Literal["resuelta", "descartada"]


class OportunidadPayload(BaseModel):
    estado: str | None = None
    nota: str | None = None
    tomar: bool = False


class SaludoPlantillaPayload(BaseModel):
    telefono: str
    nombre: str



ZONA_PANAMA = ZoneInfo("America/Panama")


def _anonimizar_texto_exportado(texto: str, nombres: list[str] | None = None) -> str:
    """Retira identificadores comunes antes de compartir una conversación."""
    resultado = str(texto or "")
    resultado = re.sub(r"https?://\S+", "[enlace oculto]", resultado, flags=re.IGNORECASE)
    resultado = re.sub(
        r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
        "[correo oculto]",
        resultado,
        flags=re.IGNORECASE,
    )
    resultado = re.sub(
        r"(?<!\w)(?:\+?\d[\s().-]*){7,15}(?!\w)",
        "[teléfono oculto]",
        resultado,
    )
    resultado = re.sub(
        r"\bCBC[-\s]?\d+\b",
        "[código de cliente oculto]",
        resultado,
        flags=re.IGNORECASE,
    )
    resultado = re.sub(
        r"\bFAC[-\s]?\d+\b",
        "[factura oculta]",
        resultado,
        flags=re.IGNORECASE,
    )
    resultado = re.sub(
        r"\b(?=[A-Z0-9-]{10,}\b)(?=[A-Z0-9-]*\d)[A-Z0-9-]+\b",
        "[código oculto]",
        resultado,
        flags=re.IGNORECASE,
    )
    for nombre in sorted(
        {n.strip() for n in nombres or [] if n and n.strip()},
        key=len,
        reverse=True,
    ):
        resultado = re.sub(
            re.escape(nombre),
            "[nombre del cliente]",
            resultado,
            flags=re.IGNORECASE,
        )
    return resultado.strip()


def _fecha_exportada(timestamp: str | None) -> str:
    if not timestamp:
        return "Fecha no disponible"
    try:
        fecha = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
        if fecha.tzinfo is None:
            fecha = fecha.replace(tzinfo=ZoneInfo("UTC"))
        return fecha.astimezone(ZONA_PANAMA).strftime("%d/%m/%Y %I:%M %p")
    except (TypeError, ValueError):
        return "Fecha no disponible"


def _crear_exportacion_conversacion(
    historial: list[dict],
    nombres: list[str] | None = None,
) -> str:
    """Crea un TXT legible y anonimizado para revisar la calidad de Bruno."""
    tipos = {"image": "Imagen", "audio": "Audio", "document": "Documento"}
    lineas = [
        "CÚBICO — CONVERSACIÓN ANONIMIZADA",
        "Uso: revisión de calidad de Bruno",
        "Los identificadores comunes fueron ocultados automáticamente.",
        "Revisa el archivo antes de compartirlo por si el cliente escribió otros datos personales.",
        "",
    ]
    for mensaje in historial:
        role = str(mensaje.get("role") or "")
        autor_tipo = str(mensaje.get("autor_tipo") or "").strip().lower()
        operador = str(mensaje.get("operador") or "").strip()
        modo_envio = str(mensaje.get("modo_envio") or "").strip().lower()
        if role == "user" or autor_tipo == "cliente":
            rol = "Cliente"
        elif autor_tipo == "bruno":
            rol = "Bruno"
        elif autor_tipo == "humano" or role == "humano":
            rol = f"Equipo de Cúbico — {operador}" if operador else "Equipo de Cúbico"
            if modo_envio == "asistido_bruno":
                rol += " (redacción asistida por Bruno)"
        elif autor_tipo == "plantilla":
            rol = f"Plantilla enviada por {operador}" if operador else "Notificación automática"
        elif role == "assistant":
            # Los historiales antiguos no registraban quién inició el envío.
            # Es más honesto indicar la ambigüedad que atribuírselo a Bruno.
            rol = "Respuesta saliente (origen antiguo no registrado)"
        else:
            rol = "Sistema"
        contenido = _anonimizar_texto_exportado(
            mensaje.get("content") or "",
            nombres,
        )
        tipo = tipos.get(str(mensaje.get("tipo") or ""))
        if tipo and tipo.lower() not in contenido.lower():
            contenido = f"[{tipo}] {contenido}".strip()
        if not contenido:
            contenido = f"[{tipo or 'Mensaje sin texto'}]"
        estado = str(mensaje.get("estado_entrega") or "").strip()
        error = _anonimizar_texto_exportado(
            mensaje.get("error_entrega") or "",
            nombres,
        )
        detalle = f" | Estado: {estado}" if estado else ""
        if error:
            detalle += f" | Error: {error}"
        lineas.append(
            f"[{_fecha_exportada(mensaje.get('timestamp'))}] "
            f"{rol}: {contenido}{detalle}"
        )
    return "\n".join(lineas) + "\n"


def _ultimo_mensaje_cliente_en(historial: list[dict]) -> datetime | None:
    """Fecha del último mensaje entrante; ignora respuestas y cambios operativos."""
    for mensaje in reversed(historial):
        if mensaje.get("role") != "user" or not mensaje.get("timestamp"):
            continue
        try:
            fecha = datetime.fromisoformat(str(mensaje["timestamp"]).replace("Z", "+00:00"))
            return fecha.replace(tzinfo=None)
        except (TypeError, ValueError):
            continue
    return None


def verificar_credenciales_panel(credenciales: HTTPBasicCredentials = Depends(security)) -> str:
    """
    Solo permite usuarios configurados. Una contraseña cambiada en el panel
    utiliza el hash persistido; mientras tanto se acepta la del entorno.
    """
    if not panel_profile.authenticate(credenciales.username, credenciales.password, USUARIOS_PANEL):
        raise HTTPException(
            status_code=401,
            detail="Credenciales inválidas",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credenciales.username


class PerfilPayload(BaseModel):
    nombre: str = Field(min_length=1, max_length=80)
    foto: str | None = Field(default=None, max_length=550_000)


class ContrasenaPayload(BaseModel):
    actual: str = Field(min_length=1, max_length=256)
    nueva: str = Field(min_length=10, max_length=128)


@router.get("/perfil")
def obtener_perfil_panel(usuario: str = Depends(verificar_credenciales_panel)):
    return panel_profile.get_profile(usuario)


@router.put("/perfil")
def guardar_perfil_panel(payload: PerfilPayload, usuario: str = Depends(verificar_credenciales_panel)):
    if not payload.nombre.strip():
        raise HTTPException(status_code=422, detail="Escribe tu nombre")
    try:
        return panel_profile.save_profile(usuario, payload.nombre, payload.foto)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/perfil/contrasena")
def cambiar_contrasena_panel(payload: ContrasenaPayload, usuario: str = Depends(verificar_credenciales_panel)):
    if not panel_profile.authenticate(usuario, payload.actual, USUARIOS_PANEL):
        raise HTTPException(status_code=400, detail="La contraseña actual no es correcta")
    if payload.actual == payload.nueva:
        raise HTTPException(status_code=422, detail="Elige una contraseña diferente")
    panel_profile.change_password(usuario, payload.nueva)
    return {"status": "ok"}


def _validar_operador_conversacion(
    telefono: str,
    usuario: str,
    requiere_control: bool = False,
):
    """Impide respuestas cruzadas entre trabajadores con paneles desactualizados."""
    sesion = obtener_sesion_existente(telefono)
    if sesion is None:
        raise HTTPException(status_code=404, detail="No existe esa conversación")
    activa = bool(getattr(sesion, "atencion_humana_directa", False))
    operador = getattr(sesion, "atencion_humana_por", None)
    if activa and operador and operador != usuario:
        raise HTTPException(
            status_code=409,
            detail=f"Esta conversación está siendo atendida por {operador}.",
        )
    if requiere_control and (not activa or operador != usuario):
        raise HTTPException(
            status_code=409,
            detail="Debes tomar el control de esta conversación antes de enviar directamente.",
        )
    return sesion


@router.get("/informes-diarios")
def informes_diarios_panel(usuario: str = Depends(verificar_credenciales_panel)):
    if usuario not in usuarios_informes():
        raise HTTPException(status_code=403, detail="Estos informes son para los usuarios autorizados")
    return listar_informes()


class PreferenciasAvisosPayload(BaseModel):
    categoria: Literal["ambos", "alertas", "chats"]


@router.get("/notificaciones/preferencias")
def preferencias_avisos_panel(usuario: str = Depends(verificar_credenciales_panel)):
    return {"categoria": notification_preferences.obtener(usuario)}


@router.put("/notificaciones/preferencias")
def guardar_preferencias_avisos_panel(payload: PreferenciasAvisosPayload, usuario: str = Depends(verificar_credenciales_panel)):
    return {"categoria": notification_preferences.guardar(usuario, payload.categoria)}


@router.get("/alertas/paquetes")
def alertas_paquetes_panel(usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.package_alerts import listar_alertas
    return listar_alertas()


@router.get("/push/config")
def configuracion_push(usuario: str = Depends(verificar_credenciales_panel)):
    return {
        "disponible": push_configurado(),
        "public_key": settings.PUSH_VAPID_PUBLIC_KEY if push_configurado() else "",
    }


@router.post("/push/prueba")
async def probar_push_panel(usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.push_notifications import enviar_prueba_push
    return await enviar_prueba_push(usuario)


@router.get("/alertas/papelera")
def alertas_papelera(usuario: str = Depends(verificar_credenciales_panel)):
    return listar_archivadas()


@router.post("/alertas/archivar")
def archivar_alerta_panel(payload: ArchivarAlertaPayload, usuario: str = Depends(verificar_credenciales_panel)):
    return archivar_alerta(payload.clave, payload.titulo, payload.descripcion, payload.motivo, usuario)


@router.post("/alertas/{alerta_id}/restaurar")
def restaurar_alerta_panel(alerta_id: int, usuario: str = Depends(verificar_credenciales_panel)):
    # Restaurar es idempotente: otro operador puede haberlo hecho ya.
    restaurar_alerta(alerta_id)
    return {"restaurada": True}


@router.post("/push/suscripcion")
def registrar_push(
    payload: SuscripcionPushPayload,
    usuario: str = Depends(verificar_credenciales_panel),
):
    if not push_configurado():
        raise HTTPException(status_code=503, detail="Notificaciones push no configuradas")
    try:
        guardar_suscripcion_push(usuario, payload.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {"ok": True}


@router.delete("/push/suscripcion")
def borrar_push(
    payload: SuscripcionPushPayload,
    usuario: str = Depends(verificar_credenciales_panel),
):
    return {"ok": True, "eliminada": eliminar_suscripcion_push(payload.endpoint)}


@router.get("/conversaciones")
def listar_conversaciones(usuario: str = Depends(verificar_credenciales_panel)):
    """
    Vista general: las conversaciones más recientes con su último
    mensaje, para el panel tipo "cámaras de seguridad".
    """
    resultado = []
    nombres_disponibles = True
    for sesion in listar_todas_sesiones():
        nombre = None
        if sesion.codigo_cliente_verificado and nombres_disponibles:
            try:
                info = obtener_nombre_completo_cliente(sesion.codigo_cliente_verificado)
                if info.get("encontrado"):
                    nombre = info["nombre_completo"]
            except SQLAlchemyError:
                # Billing/customer DB availability must not hide the separate chat store.
                nombres_disponibles = False
                logger.exception("No se pudieron cargar nombres; se mostrarán los teléfonos")

        historial = sesion.obtener_historial()
        ultimo_mensaje = None
        ultimo_mensaje_cliente = None
        if historial:
            ultimo = historial[-1]
            ultimo_mensaje = {
                "rol": ultimo.get("role"),
                "contenido": ultimo.get("content"),
                "timestamp": ultimo.get("timestamp"),
                "id": ultimo.get("whatsapp_message_id"),
                "estado_entrega": ultimo.get("estado_entrega"),
                "error_entrega": ultimo.get("error_entrega"),
            }
            ultimo_cliente = next(
                (mensaje for mensaje in reversed(historial) if mensaje.get("role") == "user"),
                None,
            )
            if ultimo_cliente:
                ultimo_mensaje_cliente = {
                    "contenido": ultimo_cliente.get("content"),
                    "timestamp": ultimo_cliente.get("timestamp"),
                    "id": ultimo_cliente.get("whatsapp_message_id"),
                }
        ultimo_cliente_en = _ultimo_mensaje_cliente_en(historial)

        resultado.append({
            "telefono": sesion.telefono,
            "nombre": nombre,
            "codigo_cliente_verificado": sesion.codigo_cliente_verificado,
            "tipo_cliente_verificado": sesion.tipo_cliente_verificado,
            "estado": sesion.estado,
            "necesita_atencion_humana": sesion.necesita_atencion_humana,
            "aviso_retiro_pendiente": sesion.aviso_retiro_pendiente,
            "solicitud_domicilio_pendiente": sesion.solicitud_domicilio_pendiente,
            "motivo_escalamiento": sesion.motivo_escalamiento or None,
            "contexto_atencion": attention_context(sesion.motivo_escalamiento, historial, sesion.necesita_atencion_humana),
            "atencion_humana_directa": bool(sesion.atencion_humana_directa),
            "atencion_humana_por": sesion.atencion_humana_por,
            "atencion_humana_desde": (
                sesion.atencion_humana_desde.isoformat() + "Z"
                if sesion.atencion_humana_desde else None
            ),
            "actualizado_en": sesion.actualizado_en.isoformat() + "Z" if sesion.actualizado_en else None,
            "paquetes_a_retirar": sesion.paquetes_a_retirar,
            "direccion_domicilio": sesion.direccion_domicilio,
            "paquetes_a_domicilio": sesion.paquetes_a_domicilio,
            "pago_reportado": bool(sesion.pago_reportado),
            "pago_confirmado": bool(sesion.pago_confirmado),
            "paquetes_preparados": bool(sesion.paquetes_preparados),
            "domicilio_coordinado": bool(sesion.domicilio_coordinado),
            "entregado": bool(sesion.entregado),
            "metodo_pago_reportado": sesion.metodo_pago_reportado,
            "monto_pago_reportado": sesion.monto_pago_reportado,
            "uso": obtener_uso_por_telefono(sesion.telefono),
            "ultimo_mensaje": ultimo_mensaje,
            "ultimo_mensaje_cliente": ultimo_mensaje_cliente,
            "tiene_no_leidos": bool(
                ultimo_cliente_en
                and (
                    sesion.ultimo_leido_panel is None
                    or ultimo_cliente_en > sesion.ultimo_leido_panel
                )
            ),
        })
    return resultado


@router.get("/resumen")
def obtener_resumen_panel(usuario: str = Depends(verificar_credenciales_panel)):
    """Métricas reales usadas por el inicio del panel."""
    sesiones = listar_todas_sesiones(limite=500)
    inicio_hoy = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    uso = obtener_resumen_uso(30)
    activas_hoy = [s for s in sesiones if s.actualizado_en and s.actualizado_en >= inicio_hoy]
    solicitudes = [
        s for s in sesiones
        if (s.aviso_retiro_pendiente or s.solicitud_domicilio_pendiente) and not s.entregado
    ]
    oportunidades = listar_oportunidades_comerciales()
    return {
        "conversaciones_hoy": len(activas_hoy),
        "atencion_humana": sum(1 for s in sesiones if s.necesita_atencion_humana),
        "retiros": sum(1 for s in solicitudes if s.aviso_retiro_pendiente),
        "domicilios": sum(1 for s in solicitudes if s.solicitud_domicilio_pendiente),
        "pagos_por_confirmar": sum(
            1 for s in sesiones if s.pago_reportado and not s.pago_confirmado
        ),
        "listos": sum(1 for s in solicitudes if s.paquetes_preparados and not s.entregado),
        "oportunidades_nuevas": sum(
            1 for oportunidad in oportunidades
            if oportunidad["estado"] == "nueva"
        ),
        "oportunidades_activas": sum(
            1 for oportunidad in oportunidades
            if oportunidad["estado"] not in {"ganada", "no_concretada"}
        ),
        "costo_ia_30_dias": uso["costo_usd"],
        "tokens_30_dias": uso["tokens_totales"],
    }


@router.get("/oportunidades")
def obtener_oportunidades_panel(usuario: str = Depends(verificar_credenciales_panel)):
    """Bandeja comercial resumida; no genera ni decide tarifas."""
    return listar_oportunidades_comerciales()


@router.post("/oportunidad/{oportunidad_id}")
def modificar_oportunidad_panel(
    oportunidad_id: int,
    payload: OportunidadPayload,
    usuario: str = Depends(verificar_credenciales_panel),
):
    oportunidades = listar_oportunidades_comerciales()
    oportunidad = next(
        (item for item in oportunidades if item["id"] == oportunidad_id),
        None,
    )
    if oportunidad is None:
        raise HTTPException(status_code=404, detail="La oportunidad no existe")
    asignado = oportunidad.get("asignado_a")
    if asignado and asignado != usuario:
        raise HTTPException(
            status_code=409,
            detail=f"Esta oportunidad está siendo revisada por {asignado}.",
        )
    nuevo_estado = payload.estado
    if payload.tomar and nuevo_estado is None and oportunidad["estado"] == "nueva":
        nuevo_estado = "en_revision"
    try:
        return actualizar_oportunidad_comercial(
            oportunidad_id,
            estado=nuevo_estado,
            asignado_a=usuario if payload.tomar or nuevo_estado or payload.nota else None,
            nota=payload.nota,
        )
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/actividad")
def listar_actividad_panel(usuario: str = Depends(verificar_credenciales_panel)):
    """Polling liviano para mensajes nuevos, no leídos y control humano."""
    actividad = []
    for sesion in listar_todas_sesiones(limite=100):
        historial = sesion.obtener_historial()
        ultimo = historial[-1] if historial else None
        ultimo_cliente = next(
            (mensaje for mensaje in reversed(historial) if mensaje.get("role") == "user"),
            None,
        )
        ultimo_cliente_en = _ultimo_mensaje_cliente_en(historial)
        actividad.append({
            "telefono": sesion.telefono,
            "actualizado_en": (
                sesion.actualizado_en.isoformat() + "Z" if sesion.actualizado_en else None
            ),
            "necesita_atencion_humana": bool(sesion.necesita_atencion_humana),
            "motivo_escalamiento": sesion.motivo_escalamiento or None,
            "contexto_atencion": attention_context(sesion.motivo_escalamiento, historial, sesion.necesita_atencion_humana),
            "atencion_humana_directa": bool(sesion.atencion_humana_directa),
            "atencion_humana_por": sesion.atencion_humana_por,
            "atencion_humana_desde": (
                sesion.atencion_humana_desde.isoformat() + "Z"
                if sesion.atencion_humana_desde else None
            ),
            "ultimo_mensaje": ({
                "rol": ultimo.get("role"),
                "contenido": ultimo.get("content"),
                "timestamp": ultimo.get("timestamp"),
                "id": ultimo.get("whatsapp_message_id"),
                "estado_entrega": ultimo.get("estado_entrega"),
                "error_entrega": ultimo.get("error_entrega"),
            } if ultimo else None),
            "ultimo_mensaje_cliente": ({
                "contenido": ultimo_cliente.get("content"),
                "timestamp": ultimo_cliente.get("timestamp"),
                "id": ultimo_cliente.get("whatsapp_message_id"),
            } if ultimo_cliente else None),
            "tiene_no_leidos": bool(
                ultimo_cliente_en
                and (
                    sesion.ultimo_leido_panel is None
                    or ultimo_cliente_en > sesion.ultimo_leido_panel
                )
            ),
        })
    return actividad


def _nombre_cliente(sesion) -> str | None:
    if not sesion.codigo_cliente_verificado:
        return None
    try:
        info = obtener_nombre_completo_cliente(sesion.codigo_cliente_verificado)
        return info.get("nombre_completo") if info.get("encontrado") else None
    except Exception:
        return None


def _estado_paquetes_solicitud(paquetes, facturas):
    """Usa facturas del titular y exige encontrar todos los trackings."""
    buscados = {p.strip().upper() for p in re.split(r"[,;\n]+", paquetes or "") if p.strip()}
    if not buscados:
        return None
    coincidencias = {}
    for factura in facturas.get("facturas", []):
        for paquete in factura.get("paquetes", []):
            tracking = str(paquete.get("tracking") or "").strip().upper()
            if tracking in buscados:
                if tracking in coincidencias:
                    return None
                coincidencias[tracking] = (factura, paquete)
    if coincidencias.keys() != buscados:
        return None
    asociadas = list({id(f): f for f, _ in coincidencias.values()}.values())
    return {
        "entregados": all(str(p.get("estado_cargo") or "").strip().lower() == "entregado"
                          for _, p in coincidencias.values()),
        "pagados": all(f.get("saldo_pendiente") == 0 for f in asociadas),
    }


def _trackings_solicitud(sesion, tipo):
    return getattr(sesion, {"retiro": "paquetes_a_retirar", "domicilio": "paquetes_a_domicilio"}.get(tipo, ""), None)


def _exigir_factura_pagada(sesion, tipo=None) -> dict:
    """Bloquea la preparación/entrega si no existe una factura saldada."""
    if not sesion.codigo_cliente_verificado:
        raise HTTPException(
            status_code=409,
            detail="Primero debe verificarse el cliente y asociarse una factura",
        )
    try:
        facturas = consultar_facturas_por_codigo(sesion.codigo_cliente_verificado)
    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail="No se pudo comprobar el estado del pago en facturación",
        ) from error
    if not facturas.get("encontrado") or facturas.get("cantidad_facturas", 0) < 1:
        raise HTTPException(
            status_code=409,
            detail="No se puede continuar: el cliente todavía no tiene una factura asociada",
        )
    alcance = _estado_paquetes_solicitud(_trackings_solicitud(sesion, tipo), facturas)
    if alcance is not None and alcance["pagados"]:
        return facturas
    if float(facturas.get("saldo_pendiente_total") or 0) > .01:
        raise HTTPException(
            status_code=409,
            detail="Aún existe saldo pendiente; primero debe confirmarse el pago",
        )
    return facturas


def _exigir_identidad_verificada(sesion) -> str:
    codigo = str(sesion.codigo_cliente_verificado or "").strip()
    if not codigo:
        raise HTTPException(
            status_code=409,
            detail="Primero verifica manualmente al cliente o agencia.",
        )
    return codigo


def _trackings_listos(codigo_cliente: str) -> list[str]:
    """Obtiene de la base real los paquetes notificados que pueden gestionarse."""
    try:
        resultado = consultar_paquetes_por_codigo(codigo_cliente)
    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail="No se pudieron consultar los paquetes en la base de datos.",
        ) from error
    if not resultado.get("encontrado"):
        raise HTTPException(status_code=404, detail="El cliente ya no existe en la base de datos.")
    return [
        str(paquete.get("tracking")).strip()
        for paquete in resultado.get("paquetes", [])
        if paquete.get("tracking") and paquete.get("estado_cargo") == "notificado"
    ]


@router.post("/operacion/{telefono}")
def control_operativo_manual(
    telefono: str,
    body: dict,
    usuario: str = Depends(verificar_credenciales_panel),
):
    """Permite recuperar desde el panel un flujo que Bruno no terminó."""
    sesion = obtener_sesion_existente(telefono)
    if sesion is None:
        raise HTTPException(status_code=404, detail="No existe esa conversación")

    accion = str(body.get("accion") or "").strip().lower()
    if accion == "verificar":
        codigo_solicitado = str(body.get("codigo") or "").strip()
        if not codigo_solicitado:
            raise HTTPException(status_code=400, detail="Escribe el código del cliente o agencia")
        try:
            identidad = obtener_nombre_completo_cliente(codigo_solicitado)
        except Exception as error:
            raise HTTPException(
                status_code=502,
                detail="No se pudo comprobar el código en la base de datos",
            ) from error
        if not identidad.get("encontrado"):
            raise HTTPException(
                status_code=404,
                detail="Ese código no corresponde a un cliente o agencia activa",
            )
        codigo = identidad["codigo_cliente"]
        codigo_anterior = str(sesion.codigo_cliente_verificado or "").strip()
        if codigo_anterior and codigo_anterior != codigo and not body.get("confirmar_reemplazo"):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"La conversación ya está asociada a {codigo_anterior}. "
                    "Confirma el reemplazo para continuar."
                ),
            )
        actualizar_sesion(
            telefono,
            estado="verificado",
            codigo_cliente_temporal=None,
            codigo_cliente_verificado=codigo,
            tipo_cliente_verificado=identidad.get("tipo_cliente") or "cbc",
        )
        return {
            "status": "ok",
            "accion": accion,
            "codigo": codigo,
            "tipo_cliente": identidad.get("tipo_cliente") or "cbc",
            "nombre": identidad.get("nombre_completo"),
            "operador": usuario,
        }

    cancelaciones = {
        "cancelar_retiro": {
            "aviso_retiro_pendiente": False,
            "paquetes_a_retirar": None,
            "paquetes_preparados": False,
        },
        "cancelar_domicilio": {
            "solicitud_domicilio_pendiente": False,
            "direccion_domicilio": None,
            "paquetes_a_domicilio": None,
            "paquetes_preparados": False,
            "domicilio_coordinado": False,
        },
        "cancelar_pago": {
            "pago_reportado": False,
            "pago_confirmado": False,
            "metodo_pago_reportado": None,
            "monto_pago_reportado": None,
            "referencia_pago_reportado": None,
            "fecha_pago_reportado": None,
            "comprobante_media_id": None,
        },
    }
    if accion == "cancelar_pago" and payment_receipts.pendientes(sesion):
        raise HTTPException(status_code=409, detail="Archiva los comprobantes desde Solicitudes")
    if accion in cancelaciones:
        actualizar_sesion(telefono, **cancelaciones[accion])
        return {"status": "ok", "accion": accion, "operador": usuario}

    if accion in {"crear_retiro", "crear_domicilio"}:
        codigo = _exigir_identidad_verificada(sesion)
        trackings = _trackings_listos(codigo)
        if not trackings:
            raise HTTPException(
                status_code=409,
                detail="No hay paquetes notificados disponibles para crear esta solicitud",
            )
        reiniciar = {
            "entregado": False,
            "paquetes_preparados": False,
            "domicilio_coordinado": False,
        }
        if accion == "crear_retiro":
            actualizar_sesion(
                telefono,
                **reiniciar,
                aviso_retiro_pendiente=True,
                solicitud_domicilio_pendiente=False,
                paquetes_a_retirar=", ".join(trackings),
                paquetes_a_domicilio=None,
            )
            tipo = "retiro"
        else:
            direccion = " ".join(str(body.get("direccion") or "").split()).strip()
            if not direccion:
                raise HTTPException(
                    status_code=400,
                    detail="Escribe la dirección exacta para crear el domicilio",
                )
            actualizar_sesion(
                telefono,
                **reiniciar,
                aviso_retiro_pendiente=False,
                solicitud_domicilio_pendiente=True,
                direccion_domicilio=direccion,
                paquetes_a_retirar=None,
                paquetes_a_domicilio=", ".join(trackings),
            )
            tipo = "domicilio"
        return {
            "status": "ok",
            "accion": accion,
            "tipo": tipo,
            "trackings": trackings,
            "operador": usuario,
        }

    if accion == "pago_por_comprobar":
        monto = body.get("monto")
        if monto is not None and monto != "":
            try:
                monto = round(float(monto), 2)
            except (TypeError, ValueError) as error:
                raise HTTPException(status_code=400, detail="El monto no es válido") from error
            if monto <= 0:
                raise HTTPException(status_code=400, detail="El monto debe ser mayor que cero")
        else:
            monto = None
        actualizar_sesion(
            telefono,
            pago_reportado=True,
            pago_confirmado=False,
            monto_pago_reportado=monto,
            metodo_pago_reportado=(str(body.get("metodo") or "").strip() or "Revisión manual"),
            referencia_pago_reportado=(str(body.get("referencia") or "").strip() or None),
            fecha_pago_reportado=(str(body.get("fecha") or "").strip() or None),
        )
        return {"status": "ok", "accion": accion, "operador": usuario}

    raise HTTPException(status_code=400, detail="Acción operativa inválida")


@router.get("/solicitudes")
def listar_solicitudes(usuario: str = Depends(verificar_credenciales_panel), telefono: str = ""):
    """Retiros, domicilios y comprobantes generados desde WhatsApp."""
    if telefono:
        sesion = obtener_sesion_existente(telefono)
        return _serializar_solicitudes([sesion] if sesion else [])
    return _serializar_solicitudes(listar_todas_sesiones(limite=500))


def _serializar_solicitudes(sesiones):
    solicitudes = []
    for sesion in sesiones:
        recibos_pendientes = payment_receipts.pendientes(sesion)
        comprobante_pendiente = bool(recibos_pendientes or (sesion.pago_reportado and not sesion.pago_confirmado))
        if sesion.entregado and not comprobante_pendiente:
            continue
        tipos = []
        if sesion.aviso_retiro_pendiente:
            tipos.append("retiro")
        if sesion.solicitud_domicilio_pendiente:
            tipos.append("domicilio")
        # Un comprobante siempre debe llegar a la cola. Si ya existe un
        # retiro/domicilio se integra allí; si no, crea un caso exclusivo
        # de pago para que ningún operador lo pierda.
        if comprobante_pendiente and not tipos:
            tipos.append("pago")
        entregas_visibles = 0
        for tipo in tipos + (["pago"] if comprobante_pendiente and "pago" not in tipos else []):
            if tipo == "pago" and entregas_visibles:
                continue
            facturas = {}
            monto_pendiente = None
            pago_confirmado_sistema = False
            detalle_facturas = []
            factura_sugerida = None
            tiene_facturas = False
            if sesion.codigo_cliente_verificado:
                try:
                    facturas = consultar_facturas_por_codigo(sesion.codigo_cliente_verificado)
                    tiene_facturas = bool(
                        facturas.get("encontrado")
                        and facturas.get("cantidad_facturas", 0) > 0
                    )
                    if tiene_facturas:
                        monto_pendiente = facturas.get("saldo_pendiente_total")
                        pago_confirmado_sistema = float(monto_pendiente or 0) <= .01
                        detalle_facturas = [
                            factura for factura in facturas.get("facturas", [])
                            if factura.get("saldo_pendiente", 0) > 0
                        ]
                        # Un importe o una única factura no prueba que el comprobante
                        # corresponda a esa compra. La asociación siempre es explícita.
                except Exception:
                    monto_pendiente = None
            pago_confirmado_panel = bool(sesion.pago_confirmado and not recibos_pendientes)
            paquetes_factura = [
                paquete.get("tracking")
                for factura in detalle_facturas
                for paquete in factura.get("paquetes", [])
                if paquete.get("tracking")
            ]
            if tipo == "retiro":
                detalle_paquetes = sesion.paquetes_a_retirar
                direccion = "Sucursal Cúbico"
            elif tipo == "domicilio":
                detalle_paquetes = sesion.paquetes_a_domicilio
                direccion = sesion.direccion_domicilio
            else:
                detalle_paquetes = ", ".join(paquetes_factura) or (
                    "Comprobante recibido por WhatsApp"
                    if sesion.comprobante_media_id
                    else "Pago marcado manualmente para revisión"
                )
                direccion = "No aplica"

            alcance = _estado_paquetes_solicitud(_trackings_solicitud(sesion, tipo), facturas)
            if alcance and alcance["entregados"]:
                continue
            if tipo != "pago":
                entregas_visibles += 1
            pago_solicitud = bool(alcance and alcance["pagados"])

            solicitudes.append({
                "telefono": sesion.telefono,
                "nombre": _nombre_cliente(sesion) or sesion.telefono,
                "codigo_cliente": sesion.codigo_cliente_verificado,
                "tipo": tipo,
                "token_entrega": token_entrega(sesion, tipo) if tipo != "pago" else None,
                "paquetes": detalle_paquetes,
                "direccion": direccion,
                "ficha_domicilio": obtener_ficha(sesion) if tipo == "domicilio" else None,
                "monto_pendiente": monto_pendiente,
                "monto_reportado": sesion.monto_pago_reportado,
                "metodo_reportado": sesion.metodo_pago_reportado,
                "referencia_reportada": sesion.referencia_pago_reportado,
                "fecha_reportada": sesion.fecha_pago_reportado,
                "diferencia_pago": (
                    round(float(sesion.monto_pago_reportado) - float(monto_pendiente), 2)
                    if sesion.monto_pago_reportado is not None and monto_pendiente is not None
                    else None
                ),
                "facturas_pendientes": detalle_facturas,
                "factura_sugerida": factura_sugerida,
                "pago_reportado": bool(sesion.pago_reportado or recibos_pendientes),
                "pago_confirmado": pago_confirmado_panel,
                "pago_confirmado_sistema": pago_confirmado_sistema,
                "paquetes_pagados_sistema": pago_solicitud,
                "requiere_verificacion": not bool(sesion.codigo_cliente_verificado),
                "requiere_factura": bool(sesion.codigo_cliente_verificado) and not tiene_facturas,
                "pago_resuelto": (
                    pago_confirmado_sistema or pago_solicitud
                    if tipo != "pago"
                    else pago_confirmado_sistema or pago_confirmado_panel
                ),
                "paquetes_preparados": bool(sesion.paquetes_preparados),
                "domicilio_coordinado": bool(sesion.domicilio_coordinado),
                "comprobantes": recibos_pendientes,
                "tiene_comprobante": bool(sesion.comprobante_media_id or recibos_pendientes),
                "comprobante_media_id": sesion.comprobante_media_id,
                "revisiones_comprobante": json.loads(getattr(sesion, "revisiones_comprobante_json", None) or "[]"),
                "actualizado_en": (
                    (sesion.solicitud_actualizada_en or sesion.actualizado_en).isoformat() + "Z"
                    if (sesion.solicitud_actualizada_en or sesion.actualizado_en) else None
                ),
            })
    solicitudes.sort(key=lambda item: item["actualizado_en"] or "", reverse=True)
    return solicitudes


def _ruta_actual(usuario, fecha, zona):
    validar_filtros(fecha, zona)
    # No limitar a los 500 chats recientes: un domicilio antiguo sigue pendiente.
    from app.db import session_store as store
    from app.services.operational_context import service_block
    with store.SessionSesiones() as db:
        sesiones = db.query(store.Sesion).filter(
            store.Sesion.solicitud_domicilio_pendiente.is_(True),
            store.Sesion.entregado.is_not(True),
        ).all()
        solicitudes = _serializar_solicitudes(sesiones)
    return construir_ruta(solicitudes, usuario, fecha, zona, service_block("domicilios"))


@router.get("/entregas")
def consultar_entregas_panel(response: Response, fecha: str = "", usuario: str = Depends(verificar_credenciales_panel)):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return listar_entregas(fecha or hoy_domicilios().isoformat())
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post("/ruta/domicilio-manual")
def crear_domicilio_para_ruta(body: dict, usuario: str = Depends(verificar_credenciales_panel)):
    from app.db.database import SessionLocal
    from app.tools.clientes import buscar_identidad_activa_por_codigo
    from app.services.delivery_cases import crear_domicilio_manual

    codigo = str(body.get("codigo") or "").strip()
    if not codigo:
        raise HTTPException(status_code=400, detail="Escribe el casillero del cliente")
    with SessionLocal() as db:
        tipo, identidad, codigo = buscar_identidad_activa_por_codigo(db, codigo)
        if identidad is None:
            raise HTTPException(status_code=404, detail="No encontramos ese casillero activo")
        telefono = contact_messages.telefono_normalizado(identidad.telefono)
    if not telefono:
        raise HTTPException(status_code=409, detail="El casillero no tiene un teléfono válido en Cúbico")
    trackings = _trackings_listos(codigo)
    if not trackings:
        raise HTTPException(status_code=409, detail="Ese casillero no tiene paquetes disponibles para entrega")
    try:
        ficha = crear_domicilio_manual(telefono, codigo, tipo, trackings, {
            "direccion": body.get("direccion"),
            "zona": body.get("zona") or "por_definir",
            "fecha_confirmada": body.get("fecha") or hoy_domicilios().isoformat(),
        }, usuario)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return {"status": "ok", "ficha": ficha, "mensaje_enviado": False}


@router.get("/ruta")
def consultar_ruta_panel(response: Response, fecha: str = "", zona: str = "todas", usuario: str = Depends(verificar_credenciales_panel)):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return _ruta_actual(usuario, fecha or hoy_domicilios().isoformat(), zona)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:
        logger.error("No se pudo consultar la ruta (%s)", type(error).__name__)
        raise HTTPException(status_code=503, detail="No se pudo comprobar la ruta. Actualiza antes de salir") from error


@router.post("/ruta")
def guardar_ruta_panel(body: dict, response: Response, usuario: str = Depends(verificar_credenciales_panel)):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        fecha, zona = body.get("fecha"), body.get("zona")
        validar_filtros(fecha, zona)
        ruta = _ruta_actual(usuario, fecha, zona)
        guardar_plan(ruta, usuario, body)
        return _ruta_actual(usuario, fecha, zona)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except Exception as error:
        logger.error("No se pudo guardar el plan de ruta (%s)", type(error).__name__)
        raise HTTPException(status_code=503, detail="No se pudo guardar. Actualiza para comprobar el estado antes de continuar") from error


@router.post("/solicitud/{telefono}/domicilio/hoy")
def agregar_domicilio_hoy(telefono: str, body: dict, usuario: str = Depends(verificar_credenciales_panel)):
    fecha = hoy_domicilios()
    if fecha.weekday() >= 5:
        raise HTTPException(status_code=409, detail="La ruta de domicilios funciona de lunes a viernes")
    try:
        ficha = guardar_ficha(telefono, {"fecha_confirmada": fecha.isoformat(), "hora_desde": "", "hora_hasta": ""},
                              body.get("token"), usuario)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return {"ficha": ficha, "fecha": fecha.isoformat()}


@router.post("/solicitud/{telefono}/domicilio")
def guardar_ficha_domicilio_panel(
    telefono: str, body: dict, usuario: str = Depends(verificar_credenciales_panel),
):
    """Guarda datos operativos, sin pagos, mensajes ni confirmación automática."""
    try:
        ficha = guardar_ficha(telefono, body.get("datos"), body.get("token"), usuario)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except Exception as error:
        logger.error("No se pudo guardar una ficha de domicilio (%s)", type(error).__name__)
        raise HTTPException(status_code=503, detail="No se pudo guardar la ficha; conserva tus datos y reintenta") from error
    return {"status": "ok", "ficha": ficha, "mensaje_enviado": False}


@router.post("/solicitud/{telefono}/estado")
def actualizar_estado_solicitud(
    telefono: str,
    body: dict,
    usuario: str = Depends(verificar_credenciales_panel),
):
    """Avanza un retiro o domicilio sin crear registros duplicados."""
    sesion = obtener_sesion_existente(telefono)
    if sesion is None:
        raise HTTPException(status_code=404, detail="No existe esa conversación")
    accion = body.get("accion")
    tipo = body.get("tipo")
    if tipo not in {"retiro", "domicilio", "pago"}:
        raise HTTPException(status_code=400, detail="Tipo de solicitud inválido")
    if accion in {"aprobar_comprobantes", "archivar_comprobantes"}:
        try:
            pago = payment_receipts.resolver(
                telefono, sesion.codigo_cliente_verificado, body.get("comprobantes"),
                body.get("asignaciones"), usuario, archivar=accion == "archivar_comprobantes",
            )
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except Exception as error:
            logger.error("No se pudo resolver el lote de comprobantes (%s)", type(error).__name__)
            raise HTTPException(status_code=502, detail="No se pudo confirmar el registro. Comprueba las referencias en facturación antes de reintentar.") from error
        return {"status": "ok", "pago": pago}
    if accion in {"comprobante_anterior", "confirmar_pago"} and payment_receipts.pendientes(sesion):
        raise HTTPException(status_code=409, detail="Selecciona los comprobantes en la lista del caso")
    if accion in {"pago_no_recibido", "comprobante_incorrecto", "comprobante_anterior", "excedente_por_revisar"}:
        if not sesion.pago_reportado or sesion.pago_confirmado:
            raise HTTPException(status_code=409, detail="No hay un comprobante pendiente de revisión")
        nota = str(body.get("nota") or "").strip()
        if not nota or len(nota) > 1000:
            raise HTTPException(status_code=400, detail="Escribe una nota interna de entre 1 y 1000 caracteres")
        if body.get("comprobante_media_id") != sesion.comprobante_media_id:
            raise HTTPException(status_code=409, detail="El comprobante cambió; recarga el caso antes de revisarlo")
        revisiones = json.loads(getattr(sesion, "revisiones_comprobante_json", None) or "[]")
        revisiones.append({
            "accion": accion, "nota": nota, "usuario": usuario,
            "fecha": datetime.utcnow().isoformat() + "Z",
            "comprobante_media_id": sesion.comprobante_media_id,
            "referencia": sesion.referencia_pago_reportado,
        })
        cambios_revision = {}
        if accion == "comprobante_anterior":
            revisiones[-1].update({
                "monto": sesion.monto_pago_reportado,
                "metodo": sesion.metodo_pago_reportado,
                "fecha_pago_reportada": sesion.fecha_pago_reportado,
            })
            cambios_revision.update(
                pago_reportado=False, monto_pago_reportado=None,
                metodo_pago_reportado=None, referencia_pago_reportado=None,
                fecha_pago_reportado=None, comprobante_media_id=None,
            )
        cambios_revision["revisiones_comprobante_json"] = json.dumps(revisiones, ensure_ascii=False)
        if accion == "comprobante_anterior":
            from app.db import session_store as store

            with store.SessionSesiones() as db:
                actualizados = db.query(store.Sesion).filter_by(
                    telefono=telefono, pago_reportado=True,
                    pago_confirmado=sesion.pago_confirmado,
                    comprobante_media_id=sesion.comprobante_media_id,
                    actualizado_en=sesion.actualizado_en,
                ).update({
                    **cambios_revision,
                    "actualizado_en": datetime.utcnow(),
                    "solicitud_actualizada_en": datetime.utcnow(),
                }, synchronize_session=False)
                if actualizados != 1:
                    raise HTTPException(status_code=409, detail="El caso cambió; recarga antes de archivar")
                db.commit()
        else:
            actualizar_sesion(telefono, **cambios_revision)
        return {"status": "ok", "accion": accion, "tipo": tipo}
    if tipo == "pago" and accion != "confirmar_pago":
        raise HTTPException(status_code=400, detail="Este caso solamente permite confirmar el pago")

    if accion == "confirmar_pago":
        if sesion.pago_confirmado:
            raise HTTPException(status_code=409, detail="Este comprobante ya fue procesado")
        referencia = body.get("referencia", sesion.referencia_pago_reportado)
        if referencia is not None and (not isinstance(referencia, str) or len(referencia) > 150):
            raise HTTPException(status_code=400, detail="Referencia bancaria inválida")
        resultado_pago = None
        if sesion.codigo_cliente_verificado:
            facturas = consultar_facturas_por_codigo(sesion.codigo_cliente_verificado)
            pendientes = [
                factura for factura in facturas.get("facturas", [])
                if factura.get("saldo_pendiente", 0) > 0
            ]
            if pendientes:
                if not sesion.pago_reportado or sesion.monto_pago_reportado is None:
                    raise HTTPException(
                        status_code=409,
                        detail="Primero debe existir un comprobante con monto legible",
                    )
                codigo_factura = body.get("factura_codigo")
                asignaciones = body.get("asignaciones")
                if not codigo_factura and not asignaciones:
                    raise HTTPException(
                        status_code=409,
                        detail="Selecciona la factura a la que corresponde este comprobante; no se asigna por monto",
                    )
                if body.get("comprobante_media_id") != sesion.comprobante_media_id:
                    raise HTTPException(status_code=409, detail="El comprobante cambió; recarga el caso antes de registrar el pago")
                try:
                    if asignaciones is not None:
                        resultado_pago = registrar_pago_distribuido_desde_panel(
                            sesion.codigo_cliente_verificado, asignaciones,
                            sesion.monto_pago_reportado, sesion.metodo_pago_reportado,
                            referencia, sesion.fecha_pago_reportado,
                        )
                    else:
                        resultado_pago = registrar_pago_factura_desde_panel(
                            sesion.codigo_cliente_verificado,
                            codigo_factura,
                            sesion.monto_pago_reportado,
                            sesion.metodo_pago_reportado,
                            referencia,
                            sesion.fecha_pago_reportado,
                        )
                except ValueError as error:
                    raise HTTPException(status_code=409, detail=str(error)) from error
                except Exception as error:
                    # No incluir SQL ni parámetros: contienen datos financieros.
                    origen = getattr(error, "orig", None)
                    traza = traceback.extract_tb(error.__traceback__)
                    logger.error(
                        "Fallo al registrar pago: %s, origen=%s, codigo=%s, traza=%s",
                        type(error).__name__,
                        type(origen).__name__ if origen is not None else "ninguno",
                        getattr(origen, "pgcode", None) or getattr(origen, "sqlstate", None),
                        [(frame.name, frame.lineno) for frame in traza[-6:]],
                    )
                    raise HTTPException(
                        status_code=502,
                        detail="No se pudo registrar el pago en facturación",
                    ) from error
            elif (
                not facturas.get("encontrado")
                or facturas.get("cantidad_facturas", 0) < 1
                or float(facturas.get("saldo_pendiente_total") or 0) > .01
            ):
                raise HTTPException(
                    status_code=409,
                    detail="No se puede revisar el comprobante: falta una factura asociada o aún existe saldo pendiente",
                )
        else:
            raise HTTPException(
                status_code=409,
                detail="Primero debe verificarse el cliente y asociarse una factura",
            )
        cambios = {"pago_confirmado": True}
    elif accion == "preparar":
        _exigir_factura_pagada(sesion, tipo)
        cambios = {"paquetes_preparados": True}
    elif accion == "coordinar" and tipo == "domicilio":
        _exigir_factura_pagada(sesion, tipo)
        if not sesion.paquetes_preparados:
            raise HTTPException(status_code=409, detail="Primero marca los paquetes como listos")
        try:
            coordinar_ficha(telefono, body.get("ficha_token"))
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"status": "ok", "accion": accion, "tipo": tipo}
    elif accion == "entregar" or (accion == "archivar_entrega_anterior" and tipo in {"domicilio", "retiro"}):
        try:
            registro = confirmar_entrega(telefono, tipo, body.get("entrega_token"), usuario,
                                        lambda ficha: _exigir_factura_pagada(ficha, tipo), _nombre_cliente,
                                        anterior_reportada=accion == "archivar_entrega_anterior")
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"status": "ok", "accion": accion, "tipo": tipo, "entrega": registro,
                "mensaje_enviado": False}
    else:
        raise HTTPException(status_code=400, detail="Acción inválida")

    actualizar_sesion(telefono, **cambios)
    respuesta = {"status": "ok", "accion": accion, "tipo": tipo}
    if accion == "confirmar_pago":
        respuesta["pago"] = resultado_pago
    return respuesta


@router.get("/uso")
def obtener_uso_panel(
    dias: int = 30,
    usuario: str = Depends(verificar_credenciales_panel),
):
    return obtener_resumen_uso(dias)


@router.get("/comprobante/{telefono}")
async def obtener_comprobante(
    telefono: str,
    usuario: str = Depends(verificar_credenciales_panel),
):
    """Entrega al operador el último comprobante sin exponer el token de Meta."""
    sesion = obtener_sesion_existente(telefono)
    if sesion is None or not sesion.comprobante_media_id:
        raise HTTPException(status_code=404, detail="No hay comprobante disponible")
    try:
        contenido = await descargar_imagen_de_whatsapp(sesion.comprobante_media_id)
    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail="No se pudo cargar el comprobante conservado ni descargarlo. Reintenta; este error no confirma que haya expirado",
        ) from error
    return Response(content=contenido, media_type=image_mime(contenido), headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/imagen/{telefono}/{media_id}")
async def obtener_imagen_panel(
    telefono: str,
    media_id: str,
    usuario: str = Depends(verificar_credenciales_panel),
):
    """Sirve una imagen que realmente pertenece al historial del cliente."""
    sesion = obtener_sesion_existente(telefono)
    if sesion is None:
        raise HTTPException(status_code=404, detail="No existe esa conversación")
    pertenece = sesion.comprobante_media_id == media_id or any(r["id"] == media_id for r in payment_receipts.recibos(sesion)) or any(
        item.get("tipo") == "image" and item.get("media_id") == media_id
        for item in sesion.obtener_historial()
    )
    if not pertenece:
        raise HTTPException(status_code=404, detail="Esa imagen no pertenece a la conversación")
    try:
        contenido = await descargar_imagen_de_whatsapp(media_id)
    except Exception as error:
        raise HTTPException(status_code=502, detail="No se pudo cargar la imagen conservada ni descargarla. Reintenta; este error no confirma que haya expirado") from error
    return Response(
        content=contenido,
        media_type=image_mime(contenido),
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/conversacion/{telefono}")
def obtener_conversacion(telefono: str, usuario: str = Depends(verificar_credenciales_panel)):
    """Historial completo de una conversación específica."""
    sesion = obtener_sesion_existente(telefono)
    if sesion is None:
        raise HTTPException(status_code=404, detail="No existe ninguna conversación con ese teléfono")

    return {
        "telefono": sesion.telefono,
        "historial": sesion.obtener_historial(),
        "mensajes_pausados": contact_messages.pausado(telefono),
        "contexto_atencion": attention_context(sesion.motivo_escalamiento, sesion.obtener_historial(), sesion.necesita_atencion_humana),
    }


@router.post("/conversacion/{telefono}/pausa-mensajes")
def pausar_mensajes_contacto(telefono: str, body: dict, usuario: str = Depends(verificar_credenciales_panel)):
    if obtener_sesion_existente(telefono) is None:
        raise HTTPException(status_code=404, detail="No existe esa conversación")
    try:
        return {"pausado": contact_messages.guardar(telefono, body.get("pausado"), usuario)}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.get("/conversacion/{telefono}/exportar")
def exportar_conversacion(
    telefono: str,
    usuario: str = Depends(verificar_credenciales_panel),
):
    """Descarga una copia TXT anonimizada sin modificar el historial original."""
    sesion = obtener_sesion_existente(telefono)
    if sesion is None:
        raise HTTPException(
            status_code=404,
            detail="No existe ninguna conversación con ese teléfono",
        )

    nombres = []
    if sesion.codigo_cliente_verificado:
        try:
            info = obtener_nombre_completo_cliente(sesion.codigo_cliente_verificado)
            if info.get("encontrado") and info.get("nombre_completo"):
                nombre_completo = str(info["nombre_completo"]).strip()
                nombres.append(nombre_completo)
                nombres.extend(
                    parte for parte in nombre_completo.split() if len(parte) >= 4
                )
        except Exception:
            # La descarga debe seguir disponible aunque falle la consulta
            # temporal de datos del cliente.
            pass

    contenido = _crear_exportacion_conversacion(
        sesion.obtener_historial(),
        nombres,
    )
    fecha = datetime.now(ZONA_PANAMA).strftime("%Y%m%d")
    return Response(
        content=contenido.encode("utf-8-sig"),
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="conversacion-cubico-{fecha}.txt"'
            ),
            "Cache-Control": "no-store",
        },
    )


@router.get("/audio/{telefono}/{media_id}")
async def obtener_audio_panel(
    telefono: str,
    media_id: str,
    usuario: str = Depends(verificar_credenciales_panel),
):
    """Sirve un audio del historial sin exponer el token privado de Meta."""
    sesion = obtener_sesion_existente(telefono)
    if sesion is None:
        raise HTTPException(status_code=404, detail="No existe esa conversación")
    mensaje = next(
        (
            item for item in sesion.obtener_historial()
            if item.get("tipo") == "audio" and item.get("media_id") == media_id
        ),
        None,
    )
    if mensaje is None:
        raise HTTPException(status_code=404, detail="Ese audio no pertenece a la conversación")
    try:
        contenido = await descargar_audio_de_whatsapp(media_id)
    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail="Meta ya no permitió descargar este audio",
        ) from error
    return Response(
        content=contenido,
        media_type=mensaje.get("mime_type") or "audio/ogg",
        headers={"Cache-Control": "private, max-age=60"},
    )


class ConsultaBrunoPayload(BaseModel):
    pregunta: str = Field(min_length=1, max_length=2000, pattern=r'.*\S.*')
    modo: Literal['consulta', 'borrador'] = 'consulta'
    cliente_codigo: str | None = Field(default=None, min_length=1, max_length=80)
    cliente_tipo: Literal['cbc', 'agencia'] | None = None


@router.get('/asistente/clientes')
async def buscar_clientes_asistente(q: str = Query(min_length=3, max_length=120),
                                    usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.staff_customers import search
    try:
        return await asyncio.to_thread(search, q)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception:
        logging.getLogger(__name__).exception('No se pudo buscar clientes en el asistente')
        raise HTTPException(status_code=502, detail='No se pudo consultar el registro de clientes. No significa que el cliente no exista.') from None


@router.get('/politica-pagos')
async def politica_pagos_panel(usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.payment_policy import payment_status
    return payment_status()


@router.post('/asistente')
async def consultar_bruno_general(payload: ConsultaBrunoPayload,
                                  usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.internal_assistant import query_general
    try:
        if payload.cliente_codigo:
            return await asyncio.to_thread(query_general, payload.pregunta.strip(), payload.modo,
                                           payload.cliente_codigo, payload.cliente_tipo)
        return await asyncio.to_thread(query_general, payload.pregunta.strip(), payload.modo)
    except Exception:
        logging.getLogger(__name__).exception('No se pudo completar una consulta general a Bruno')
        raise HTTPException(status_code=502, detail='No se pudo completar la consulta. No se envió nada; puedes reintentar.') from None


@router.post('/asistente/{telefono}')
async def consultar_bruno_panel(telefono: str, payload: ConsultaBrunoPayload,
                                usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.internal_assistant import query_chat, UnlinkedCustomer
    from app.tools.clientes import normalizar_codigo_cliente
    sesion = obtener_sesion_existente(telefono)
    if sesion is None:
        raise HTTPException(status_code=404, detail='No existe esa conversación')
    codigo = normalizar_codigo_cliente(sesion.codigo_cliente_verificado or '')
    try:
        result = await asyncio.to_thread(query_chat, sesion, payload.pregunta.strip(), payload.modo)
    except UnlinkedCustomer as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except Exception:
        logging.getLogger(__name__).exception('No se pudo completar una consulta interna a Bruno')
        raise HTTPException(status_code=502, detail='No se pudo completar la consulta. No se envió ningún mensaje; puedes reintentar.') from None
    actual = obtener_sesion_existente(telefono)
    if actual is None or normalizar_codigo_cliente(actual.codigo_cliente_verificado or '') != codigo or actual.tipo_cliente_verificado != sesion.tipo_cliente_verificado:
        raise HTTPException(status_code=409, detail='Cambió el cliente asociado al chat. Vuelve a consultar antes de usar el resultado.')
    return result


class BorradorAsistidoPayload(BaseModel):
    mensaje: str = Field(min_length=1, max_length=4000)


@router.post('/mejorar-borrador/{telefono}')
async def mejorar_borrador(telefono: str, body: BorradorAsistidoPayload,
                           usuario: str = Depends(verificar_credenciales_panel)):
    session = _validar_operador_conversacion(telefono, usuario)
    message = body.mensaje.strip()
    if not message:
        raise HTTPException(status_code=422, detail='Escribe primero el texto que quieres mejorar.')
    history = session.obtener_historial()
    original = next((str(m.get('content', '')) for m in reversed(history)
                     if m.get('role') == 'user'), '')
    try:
        draft = await asyncio.to_thread(redactar_respuesta_de_asesor, original, message, telefono)
    except Exception:
        logger.exception('No se pudo preparar el borrador')
        raise HTTPException(status_code=502, detail='No se pudo mejorar el texto. Se conserva tu mensaje y no se envió nada.') from None
    actual = _validar_operador_conversacion(telefono, usuario)
    if actual.obtener_historial() != history:
        raise HTTPException(status_code=409, detail='Llegó un mensaje nuevo. Revisa el chat y vuelve a preparar el borrador.')
    return {'telefono': telefono, 'borrador': draft, 'enviado': False}


@router.post('/enviar-texto/{telefono}')
@envio_unico
async def enviar_texto_revisado(telefono: str, body: dict,
                                usuario: str = Depends(verificar_credenciales_panel)):
    message = body.get('mensaje')
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        raise HTTPException(status_code=422, detail='El mensaje debe tener entre 1 y 4000 caracteres.')
    _validar_operador_conversacion(telefono, usuario)
    response = await enviar_respuesta_natural(telefono, message.strip(), message_id='',
                                             simular_escritura=False, dividir=False)
    if hasattr(response, 'is_success') and not response.is_success:
        raise HTTPException(status_code=502, detail='Meta no pudo enviar el mensaje.')
    agregar_al_historial(telefono, 'humano', message.strip(),
        whatsapp_message_id=extraer_id_mensaje_meta(response), estado_entrega='accepted',
        autor_tipo='humano', operador=usuario,
        modo_envio='revisado_bruno' if body.get('asistido') is True else 'directo')
    # Sending is not proof that an escalated case has been resolved.
    return {'status': 'enviado'}


@router.post('/responder-revisado/{telefono}')
@envio_unico
async def enviar_respuesta_revisada(telefono: str, body: dict,
                                   usuario: str = Depends(verificar_credenciales_panel)):
    from app.tools.clientes import normalizar_codigo_cliente
    mensaje = body.get('mensaje')
    if not isinstance(mensaje, str) or not mensaje.strip() or len(mensaje) > 4000:
        raise HTTPException(status_code=422, detail='La respuesta debe tener entre 1 y 4000 caracteres.')
    sesion = _validar_operador_conversacion(telefono, usuario)
    codigo = normalizar_codigo_cliente(sesion.codigo_cliente_verificado or '')
    if not codigo or normalizar_codigo_cliente(str(body.get('codigo_cliente') or '')) != codigo:
        raise HTTPException(status_code=409, detail='El cliente asociado cambió o no está verificado. Vuelve a consultar a Bruno.')
    # Human-reviewed text is sent exactly once, without a second AI rewrite.
    respuesta_meta = await enviar_respuesta_natural(telefono, mensaje.strip(), message_id='',
                                                   simular_escritura=False, dividir=False)
    if hasattr(respuesta_meta, 'is_success') and not respuesta_meta.is_success:
        raise HTTPException(status_code=502, detail='Meta no pudo enviar el mensaje')
    agregar_al_historial(telefono, 'humano', mensaje.strip(),
                        whatsapp_message_id=extraer_id_mensaje_meta(respuesta_meta),
                        estado_entrega='accepted', autor_tipo='humano', operador=usuario,
                        modo_envio='revisado_bruno')
    return {'status': 'enviado'}


@router.post("/responder/{telefono}")
@envio_unico
async def responder_cliente(
    telefono: str,
    body: dict,
    usuario: str = Depends(verificar_credenciales_panel)
):
    """
    Envía una respuesta al cliente pasando por el flujo de Bruno,
    redactando el mensaje del asesor con su tono natural.

    A diferencia del flujo de /responder por WhatsApp (que requiere un
    caso escalado activo), el panel puede responder a cualquier
    conversación existente, esté o no escalada.
    """
    mensaje = body.get("mensaje", "").strip()
    if not mensaje:
        raise HTTPException(status_code=400, detail="Mensaje vacío")

    sesion_cliente = obtener_sesion_existente(telefono)
    if sesion_cliente is None:
        raise HTTPException(status_code=404, detail="No existe ninguna conversación con ese teléfono")
    _validar_operador_conversacion(telefono, usuario)

    historial = sesion_cliente.obtener_historial()
    texto_cliente_original = next(
        (m["content"] for m in reversed(historial) if m["role"] == "user"),
        "el cliente escribió por WhatsApp",
    )

    texto_redactado = await asyncio.to_thread(
        redactar_respuesta_de_asesor, texto_cliente_original, mensaje, telefono
    )

    respuesta_meta = await enviar_respuesta_natural(
        telefono, texto_redactado, message_id="", simular_escritura=False, dividir=False
    )
    if hasattr(respuesta_meta, "is_success") and not respuesta_meta.is_success:
        raise HTTPException(status_code=502, detail="Meta no pudo enviar el mensaje")
    agregar_al_historial(
        telefono,
        "humano",
        texto_redactado,
        whatsapp_message_id=extraer_id_mensaje_meta(respuesta_meta),
        estado_entrega="accepted",
        autor_tipo="humano",
        operador=usuario,
        modo_envio="asistido_bruno",
    )

    actualizar_sesion(telefono, necesita_atencion_humana=False, motivo_escalamiento=None)

    return {"status": "enviado"}

@router.post("/atender/{telefono}")
def marcar_atendido(
    telefono: str,
    usuario: str = Depends(verificar_credenciales_panel)
):
    """Marca una conversación como atendida (baja la alerta)."""
    actualizar_sesion(telefono, necesita_atencion_humana=False)
    return {"status": "atendido"}


@router.post("/marcar-leido/{telefono}")
def marcar_leido(
    telefono: str,
    usuario: str = Depends(verificar_credenciales_panel)
):
    """Marca la conversación como leída por el trabajador en el panel."""
    actualizar_sesion(telefono, ultimo_leido_panel=datetime.utcnow())
    return {"status": "leido"}


async def _convertir_audio_webm_a_ogg(audio: bytes) -> bytes:
    """Convierte la grabación del navegador a OGG/Opus aceptado por WhatsApp."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(
            status_code=503,
            detail="El servidor todavía no tiene instalado el convertidor de audio",
        )
    proceso = await asyncio.create_subprocess_exec(
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-fflags",
        "+genpts",
        "-i",
        "pipe:0",
        "-vn",
        "-map_metadata",
        "-1",
        "-af",
        "aresample=async=1:first_pts=0",
        "-ac",
        "1",
        "-ar",
        "48000",
        "-c:a",
        "libopus",
        "-b:a",
        "32k",
        "-application",
        "voip",
        "-avoid_negative_ts",
        "make_zero",
        "-f",
        "ogg",
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        salida, error = await asyncio.wait_for(proceso.communicate(audio), timeout=30)
    except TimeoutError as exc:
        proceso.kill()
        await proceso.wait()
        raise HTTPException(status_code=504, detail="La conversión del audio tardó demasiado") from exc
    if proceso.returncode != 0 or not salida:
        detalle = error.decode("utf-8", errors="ignore")[-300:]
        raise HTTPException(status_code=400, detail=f"No se pudo procesar la grabación: {detalle}")
    return salida


@router.post("/enviar-audio/{telefono}")
async def enviar_audio_desde_panel(
    telefono: str,
    request: Request,
    usuario: str = Depends(verificar_credenciales_panel),
):
    """Recibe una grabación del panel, la normaliza y la envía por WhatsApp."""
    _validar_operador_conversacion(telefono, usuario, requiere_control=True)
    audio = await request.body()
    if not audio:
        raise HTTPException(status_code=400, detail="La grabación está vacía")
    if len(audio) > 16 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="La grabación supera el límite de 16 MB")

    mime_original = request.headers.get("content-type", "").split(";", 1)[0].lower()
    formatos_grabacion = {
        "audio/ogg", "audio/webm", "video/webm", "application/octet-stream",
        "audio/mpeg", "audio/mp4", "audio/aac", "audio/amr",
    }
    if mime_original in formatos_grabacion:
        # El navegador puede grabar estéreo o usar marcas de tiempo que iOS
        # no reproduce bien. Normalizamos siempre a la variante exacta que
        # WhatsApp exige para notas de voz: OGG, Opus, mono y 48 kHz.
        audio_meta = await _convertir_audio_webm_a_ogg(audio)
        mime_meta = "audio/ogg; codecs=opus"
        extension = "ogg"
    else:
        raise HTTPException(status_code=415, detail="El navegador produjo un formato de audio no compatible")

    try:
        media_id = await subir_audio_whatsapp(
            audio_meta,
            mime_type=mime_meta,
            nombre_archivo=f"mensaje-voz.{extension}",
        )
        respuesta_envio = await enviar_audio_whatsapp(telefono, media_id)
    except (httpx.HTTPError, RuntimeError) as error:
        raise HTTPException(status_code=502, detail=str(error)) from error

    agregar_al_historial(
        telefono,
        "humano",
        "Nota de voz",
        tipo="audio",
        media_id=media_id,
        mime_type=mime_meta,
        whatsapp_message_id=extraer_id_mensaje_meta(respuesta_envio),
        estado_entrega="accepted",
        autor_tipo="humano",
        operador=usuario,
        modo_envio="directo",
    )
    return {"status": "enviado"}


class UbicacionLocalPayload(BaseModel):
    direccion: str = Field(min_length=1, max_length=1000)
    enlace: str = Field(min_length=1, max_length=1500)
    latitud: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    longitud: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)
    confirmada: bool


@router.get('/configuracion/ubicacion')
def configuracion_ubicacion(usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.business_location import location_config
    return location_config()


@router.put('/configuracion/ubicacion')
def guardar_ubicacion(payload: UbicacionLocalPayload, usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.business_location import save_location
    try:
        return save_location(payload.model_dump(), usuario)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get('/ubicacion-local')
def ubicacion_local(usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.business_location import location_preview
    point = location_preview()
    return {'disponible': bool(point), **(point or {})}


@router.post('/enviar-ubicacion/{telefono}')
@envio_unico
async def enviar_ubicacion_desde_panel(telefono: str, body: dict,
                                      usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.business_location import location_preview
    _validar_operador_conversacion(telefono, usuario)
    point = location_preview()
    if not point:
        raise HTTPException(status_code=409, detail='La ubicación del local aún no está confirmada y configurada.')
    if not body.get('request_id') or body.get('mensaje') != point['revision']:
        raise HTTPException(status_code=409, detail='La ubicación cambió. Abre de nuevo la vista previa antes de enviar.')
    try:
        response = (await enviar_ubicacion_whatsapp(telefono, point['ubicacion']) if point['tipo'] == 'location' else
                    await enviar_mensaje_whatsapp(telefono, f"Ubicación de Cúbico: {point['ubicacion']['address']}\n{point['enlace']}"))
    except httpx.HTTPError as error:
        raise HTTPException(status_code=502, detail='No pudimos confirmar el envío. Revisa el historial antes de reenviar.') from error
    message_id = extraer_id_mensaje_meta(response)
    if not response.is_success or not message_id:
        raise HTTPException(status_code=502, detail='Meta no confirmó la ubicación. Revisa el historial; si la ventana de atención cerró, usa primero una plantilla y espera la respuesta del cliente.')
    agregar_al_historial(telefono, 'humano',
        f"Ubicación de Cúbico: {point['ubicacion']['address']}\n{point['enlace']}",
        tipo='location' if point['tipo'] == 'location' else 'text',
        ubicacion=point['ubicacion'] if point['tipo'] == 'location' else None,
        whatsapp_message_id=message_id, estado_entrega='accepted',
        autor_tipo='humano', operador=usuario, modo_envio='directo')
    return {'status': 'enviado', 'whatsapp_message_id': message_id}


TIPOS_ARCHIVO_PERMITIDOS = {
    "image": {"image/jpeg", "image/png"},
    "document": {"application/pdf"},
}


def _detectar_mime_archivo(contenido: bytes) -> str | None:
    """Valida el contenido real; no confía únicamente en el MIME del navegador."""
    if contenido.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if contenido.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if contenido.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def _nombre_archivo_seguro(nombre: str | None, predeterminado: str) -> str:
    """Conserva solo el nombre final y limita lo que se envía a Meta."""
    limpio = (nombre or predeterminado).replace("\\", "/").rsplit("/", 1)[-1].strip()
    return (limpio or predeterminado)[:180]


@router.post("/enviar-archivo/{telefono}")
async def enviar_archivo_desde_panel(
    telefono: str,
    tipo: str = Form(...),
    archivo: UploadFile = File(...),
    usuario: str = Depends(verificar_credenciales_panel),
):
    """Sube una imagen o un PDF a la Media API de Meta y lo envía al cliente."""
    _validar_operador_conversacion(telefono, usuario, requiere_control=True)
    if tipo not in TIPOS_ARCHIVO_PERMITIDOS:
        raise HTTPException(status_code=400, detail="Tipo de archivo inválido")

    contenido = await archivo.read()
    if not contenido:
        raise HTTPException(status_code=400, detail="El archivo está vacío")
    if len(contenido) > 16 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="El archivo supera el límite de 16 MB")

    mime_declarado = (archivo.content_type or "").lower()
    mime_type = _detectar_mime_archivo(contenido)
    if (
        mime_declarado not in TIPOS_ARCHIVO_PERMITIDOS[tipo]
        or mime_type not in TIPOS_ARCHIVO_PERMITIDOS[tipo]
    ):
        raise HTTPException(
            status_code=415,
            detail="El contenido del archivo no corresponde a una imagen JPG/PNG o un PDF válido",
        )

    nombre_archivo = _nombre_archivo_seguro(archivo.filename, "archivo")
    try:
        media_id = await subir_media_whatsapp(
            contenido, mime_type=mime_type, nombre_archivo=nombre_archivo
        )
        if tipo == "image":
            respuesta_envio = await enviar_imagen_whatsapp(telefono, media_id)
        else:
            respuesta_envio = await enviar_documento_whatsapp(
                telefono, media_id, nombre_archivo=nombre_archivo
            )
    except (httpx.HTTPError, RuntimeError) as error:
        return {"ok": False, "motivo": str(error)}

    if not respuesta_envio.is_success:
        return {"ok": False, "motivo": "Meta no pudo enviar el archivo"}

    agregar_al_historial(
        telefono,
        "humano",
        f"[Archivo enviado: {nombre_archivo}]",
        tipo=tipo,
        media_id=media_id,
        mime_type=mime_type,
        whatsapp_message_id=extraer_id_mensaje_meta(respuesta_envio),
        estado_entrega="accepted",
        autor_tipo="humano",
        operador=usuario,
        modo_envio="directo",
    )
    return {"ok": True}


@router.post("/plantilla/saludo")
async def enviar_plantilla_saludo(
    payload: SaludoPlantillaPayload,
    usuario: str = Depends(verificar_credenciales_panel),
):
    """Reactiva una conversación fuera de la ventana de 24h con la plantilla de saludo aprobada."""
    _validar_operador_conversacion(payload.telefono, usuario)
    nombre = payload.nombre.strip()
    if not nombre:
        raise HTTPException(status_code=400, detail="El nombre del cliente es obligatorio")

    try:
        respuesta_envio = await enviar_plantilla_whatsapp(
            payload.telefono,
            settings.WHATSAPP_TEMPLATE_SALUDO_NAME,
            [{"type": "body", "parameters": [{"type": "text", "text": nombre}]}],
            idioma=settings.WHATSAPP_TEMPLATE_SALUDO_LANGUAGE,
        )
    except (httpx.HTTPError, RuntimeError) as error:
        return {"ok": False, "motivo": str(error)}

    agregar_al_historial(
        payload.telefono,
        "humano",
        f"[Plantilla enviada: saludo a {nombre}]",
        whatsapp_message_id=extraer_id_mensaje_meta(respuesta_envio),
        estado_entrega="accepted",
        contexto_ia=contexto_plantilla_saludo(nombre),
        autor_tipo="plantilla",
        operador=usuario,
        modo_envio="plantilla",
    )
    return {"ok": True}


class InicioChatPayload(BaseModel):
    request_id: str = Field(min_length=8,max_length=128)
    plantilla: str = Field(min_length=1,max_length=100,pattern=r'^[a-z0-9_]+$')
    idioma: str = Field(min_length=2,max_length=20,pattern=r'^[a-zA-Z_]+$')
    huella: str = Field(pattern=r'^[a-f0-9]{64}$')
    valores: list[str] = Field(default_factory=list,max_length=5)
    permiso_contacto: Literal[True]


@router.get('/iniciar-chat/plantillas')
async def plantillas_inicio_chat(usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.outbound_templates import list_templates
    try:return await list_templates()
    except (ValueError,httpx.HTTPError):
        raise HTTPException(status_code=503,detail='No se pudieron cargar las plantillas aprobadas; revisa la cuenta y los permisos de Meta.') from None


@envio_unico
async def _enviar_inicio_chat(telefono,body,usuario):
    from pathlib import Path
    from app.services.outbound_templates import ai_context
    row=body['plantilla'];text=body['texto'];media=None
    if row['categoria']=='MARKETING':
        from app.services.marketing_preferences import is_suppressed
        if is_suppressed(telefono):
            raise HTTPException(status_code=409,detail='Este número pidió no recibir publicidad. No se envió la promoción.')
    if obtener_sesion_existente(telefono):_validar_operador_conversacion(telefono,usuario)
    components=[]
    if row['imagen']:
        logo=Path(__file__).resolve().parents[1]/'static'/'logo.png'
        if not logo.is_file():raise HTTPException(status_code=503,detail='No está disponible el logo para esta plantilla')
        media=await subir_media_whatsapp(logo.read_bytes(),'image/png','logo.png')
        components.append({'type':'header','parameters':[{'type':'image','image':{'id':media}}]})
    if body['valores']:
        components.append({'type':'body','parameters':[{'type':'text','text':v.strip()} for v in body['valores']]})
    obtener_o_crear_sesion(telefono)
    try:
        result=await enviar_plantilla_whatsapp(telefono,row['nombre'],components,idioma=row['idioma'])
    except (httpx.HTTPError,RuntimeError):
        raise HTTPException(status_code=502,detail='No se confirmó el envío. Revisa el historial y el diagnóstico antes de repetirlo.') from None
    message_id=extraer_id_mensaje_meta(result)
    if not message_id:raise HTTPException(status_code=502,detail='Meta no devolvió identificador. No repitas el envío sin revisarlo.')
    agregar_al_historial(telefono,'humano',text,tipo='image' if media else 'text',media_id=media,
        mime_type='image/png' if media else None,whatsapp_message_id=message_id,estado_entrega='accepted',
        contexto_ia=ai_context(row,text),autor_tipo='plantilla',operador=usuario,modo_envio='plantilla')
    # A delivery webhook may beat the HTTP response and local history insertion.
    from app.services.cost_analytics import CostEvent,SessionSesiones
    from app.db.session_store import actualizar_estado_mensaje_whatsapp
    with SessionSesiones() as db:
        event=db.query(CostEvent).filter_by(external_key='meta:'+message_id).first()
        status=event.status if event else 'accepted'
    if status!='accepted':
        from app.services.delivery_diagnostics import MetaDeliveryReceipt
        with SessionSesiones() as db:
            receipt=db.query(MetaDeliveryReceipt).filter_by(message_id=message_id,status='failed').order_by(MetaDeliveryReceipt.id.desc()).first()
            errors=json.loads(receipt.errors_json) if receipt else []
        error=next((item.get('details') or item.get('message') or item.get('title') for item in errors if item),None)
        actualizar_estado_mensaje_whatsapp(message_id,status,error)
    return {'ok':True,'telefono':telefono,'message_id':message_id,'estado':status,
            'mensaje':('Meta notificó un fallo de entrega. Revisa el historial.' if status=='failed' else
                       'Meta aceptó la solicitud. El historial mostrará entrega, lectura o fallo cuando llegue el recibo.')}


@router.post('/iniciar-chat/{telefono}')
async def iniciar_chat_panel(telefono: str,payload: InicioChatPayload,usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.outbound_templates import normalize_phone,list_templates,render
    try:
        telefono=normalize_phone(telefono)
        if obtener_sesion_existente(telefono):_validar_operador_conversacion(telefono,usuario)
        templates=await list_templates()
        row=next((r for r in templates if r['nombre']==payload.plantilla and r['idioma']==payload.idioma),None)
        if not row or row['huella']!=payload.huella:
            raise HTTPException(status_code=409,detail='La plantilla cambió o ya no está aprobada. Vuelve a cargar y revisar la vista previa.')
        text=render(row,payload.valores)
    except ValueError as error:raise HTTPException(status_code=422,detail=str(error)) from None
    except httpx.HTTPError:raise HTTPException(status_code=503,detail='No se pudo comprobar la plantilla en Meta; no se envió nada.') from None
    canonical=json.dumps({'plantilla':row,'telefono':telefono,'valores':payload.valores},sort_keys=True,ensure_ascii=False)
    return await _enviar_inicio_chat(telefono,{'request_id':payload.request_id,'mensaje':canonical,
        'plantilla':row,'texto':text,'valores':payload.valores},usuario)


@router.post("/plantilla/propuesta")
async def enviar_plantilla_propuesta(
    telefono: str = Form(...),
    nombre: str = Form(...),
    empresa: str = Form(...),
    archivo: UploadFile = File(...),
    usuario: str = Depends(verificar_credenciales_panel),
):
    """Sube un PDF y envía la plantilla de propuesta comercial aprobada, con el PDF como header."""
    _validar_operador_conversacion(telefono, usuario)
    nombre_limpio = nombre.strip()
    empresa_limpia = empresa.strip()
    if not nombre_limpio:
        raise HTTPException(status_code=400, detail="El nombre del contacto es obligatorio")
    if not empresa_limpia:
        raise HTTPException(status_code=400, detail="El nombre de la empresa es obligatorio")

    contenido = await archivo.read()
    if not contenido:
        raise HTTPException(status_code=400, detail="El archivo está vacío")
    if len(contenido) > 16 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="El archivo supera el límite de 16 MB")
    if (
        (archivo.content_type or "").lower() != "application/pdf"
        or _detectar_mime_archivo(contenido) != "application/pdf"
    ):
        raise HTTPException(status_code=415, detail="Solo se acepta un PDF para la propuesta")

    nombre_archivo = _nombre_archivo_seguro(archivo.filename, "propuesta.pdf")
    try:
        media_id = await subir_media_whatsapp(
            contenido, mime_type="application/pdf", nombre_archivo=nombre_archivo
        )
        respuesta_envio = await enviar_plantilla_whatsapp(
            telefono,
            settings.WHATSAPP_TEMPLATE_PROPUESTA_NAME,
            [
                {
                    "type": "header",
                    "parameters": [
                        {"type": "document", "document": {"id": media_id, "filename": nombre_archivo}}
                    ],
                },
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": nombre_limpio},
                        {"type": "text", "text": empresa_limpia},
                    ],
                },
            ],
            idioma=settings.WHATSAPP_TEMPLATE_PROPUESTA_LANGUAGE,
        )
    except (httpx.HTTPError, RuntimeError) as error:
        return {"ok": False, "motivo": str(error)}

    agregar_al_historial(
        telefono,
        "humano",
        f"[Plantilla enviada: propuesta para {empresa_limpia}, contacto {nombre_limpio} ({nombre_archivo})]",
        tipo="document",
        media_id=media_id,
        mime_type="application/pdf",
        whatsapp_message_id=extraer_id_mensaje_meta(respuesta_envio),
        estado_entrega="accepted",
        contexto_ia=contexto_plantilla_propuesta(
            nombre_limpio,
            empresa_limpia,
            nombre_archivo,
        ),
        autor_tipo="plantilla",
        operador=usuario,
        modo_envio="plantilla",
    )
    return {"ok": True}


@router.post("/retiro/{telefono}")
def marcar_retiro_listo(
    telefono: str,
    usuario: str = Depends(verificar_credenciales_panel)
):
    """Marca como resuelto el aviso de retiro de paquetes en el local."""
    actualizar_sesion(telefono, aviso_retiro_pendiente=False)
    return {"status": "retiro_resuelto"}


@router.post("/domicilio/{telefono}")
def marcar_domicilio_coordinado(
    telefono: str,
    usuario: str = Depends(verificar_credenciales_panel)
):
    """Marca como resuelta la solicitud de entrega a domicilio."""
    actualizar_sesion(telefono, solicitud_domicilio_pendiente=False)
    return {"status": "domicilio_resuelto"}


@router.post("/control/{telefono}")
async def tomar_control(
    telefono: str,
    body: dict,
    usuario: str = Depends(verificar_credenciales_panel)
):
    accion = body.get("accion", "tomar")
    if accion not in {"tomar", "devolver"}:
        raise HTTPException(status_code=400, detail="Acción de control inválida")
    sesion = obtener_sesion_existente(telefono)
    if sesion is None:
        raise HTTPException(status_code=404, detail="No existe esa conversación")
    control_activo = accion == "tomar"
    operador_actual = getattr(sesion, "atencion_humana_por", None)
    estaba_activo = bool(getattr(sesion, "atencion_humana_directa", False))
    forzar = bool(body.get("forzar", False))
    if control_activo and estaba_activo and operador_actual == usuario:
        return {"status": "ok", "control": True, "operador": usuario}
    if control_activo and estaba_activo and operador_actual and operador_actual != usuario and not forzar:
        raise HTTPException(
            status_code=409,
            detail=f"Esta conversación está siendo atendida por {operador_actual}.",
        )
    if not control_activo and estaba_activo and operador_actual and operador_actual != usuario:
        raise HTTPException(
            status_code=409,
            detail=f"Solo {operador_actual} puede devolver esta conversación a Bruno.",
        )
    actualizar_sesion(
        telefono,
        atencion_humana_directa=control_activo,
        atencion_humana_por=usuario if control_activo else None,
        atencion_humana_desde=datetime.utcnow() if control_activo else None,
    )
    return {
        "status": "ok",
        "control": control_activo,
        "operador": usuario if control_activo else None,
    }

@router.post("/enviar-directo/{telefono}")
@envio_unico
async def enviar_directo(
    telefono: str,
    body: dict,
    usuario: str = Depends(verificar_credenciales_panel)
):
    from app.api.whatsapp import enviar_mensaje_whatsapp, extraer_id_mensaje_meta
    from app.db.session_store import agregar_al_historial
    mensaje = body.get("mensaje", "").strip()
    if not mensaje:
        raise HTTPException(status_code=400, detail="Mensaje vacío")
    _validar_operador_conversacion(telefono, usuario, requiere_control=True)
    respuesta_meta = await enviar_mensaje_whatsapp(telefono, mensaje)
    if not respuesta_meta.is_success:
        raise HTTPException(status_code=502, detail="Meta no pudo enviar el mensaje")
    agregar_al_historial(
        telefono,
        "humano",
        mensaje,
        whatsapp_message_id=extraer_id_mensaje_meta(respuesta_meta),
        estado_entrega="accepted",
        autor_tipo="humano",
        operador=usuario,
        modo_envio="directo",
    )
    return {"status": "enviado"}

# Cost analytics uses Panama calendar dates, not rolling UTC days.
from datetime import date
from decimal import Decimal
from app.services.cost_analytics import analytics, save_expense


class GastoBot(BaseModel):
    request_id: str = Field(min_length=8, max_length=80, pattern=r'^[a-zA-Z0-9_-]+$')
    proveedor: Literal['anthropic', 'openai', 'meta', 'servidor', 'otro']
    concepto: str = Field(min_length=1, max_length=160, pattern=r'.*\S.*')
    referencia: str = Field(default='', max_length=100)
    fecha: date
    monto_usd: Decimal = Field(gt=0, le=1000000, max_digits=16, decimal_places=6, allow_inf_nan=False)


@router.get('/costos')
def costos_panel(desde: date | None = None, hasta: date | None = None,
                 agrupacion: Literal['dia','mes','ano'] = 'dia',
                 proveedor: Literal['','anthropic','openai','meta'] = '', funcion: str = '',
                 usuario: str = Depends(verificar_credenciales_panel)):
    hoy = datetime.now(ZoneInfo('America/Panama')).date()
    try:
        return analytics(desde or hoy.replace(day=1), hasta or hoy, agrupacion, proveedor, funcion)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post('/costos/gastos')
def registrar_gasto_bot(body: GastoBot, usuario: str = Depends(verificar_credenciales_panel)):
    try:
        return {'id': save_expense(body, usuario), 'status':'ok'}
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


class EstadoGastoBot(BaseModel):
    accion: Literal['archivar','restaurar']


@router.post('/costos/gastos/{gasto_id}/estado')
def estado_gasto_bot(gasto_id: int, body: EstadoGastoBot,
                     usuario: str = Depends(verificar_credenciales_panel)):
    from app.services.cost_analytics import archive_expense
    try:
        archive_expense(gasto_id, body.accion == 'archivar', usuario)
        return {'status':'ok'}
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error

from app.services.operational_context import (
    NoticeCreate, NoticeEdit, NoticeAction, ContextPreview, ContextConflict,
    list_notices, create_notice, update_notice, act_notice, history_notice,
    conflicts_for, preview_response,
)


def _context_error(error):
    if isinstance(error, ContextConflict):
        raise HTTPException(status_code=409, detail={'mensaje':str(error),'conflictos':error.conflicts}) from error
    raise HTTPException(status_code=404 if isinstance(error, LookupError) else 409, detail=str(error)) from error


@router.get('/contexto-operativo')
def contexto_operativo_panel(usuario: str = Depends(verificar_credenciales_panel)):
    return list_notices()


@router.post('/contexto-operativo')
def crear_contexto_operativo(body: NoticeCreate, usuario: str = Depends(verificar_credenciales_panel)):
    try: return create_notice(body,usuario)
    except (ValueError,LookupError) as error: _context_error(error)


@router.put('/contexto-operativo/{aviso_id}')
def editar_contexto_operativo(aviso_id: int, body: NoticeEdit, usuario: str = Depends(verificar_credenciales_panel)):
    try: return update_notice(aviso_id,body,usuario)
    except (ValueError,LookupError) as error: _context_error(error)


@router.post('/contexto-operativo/{aviso_id}/estado')
def estado_contexto_operativo(aviso_id: int, body: NoticeAction, usuario: str = Depends(verificar_credenciales_panel)):
    try: return act_notice(aviso_id,body,usuario)
    except (ValueError,LookupError) as error: _context_error(error)


@router.get('/contexto-operativo/{aviso_id}/historial')
def historial_contexto_operativo(aviso_id: int, usuario: str = Depends(verificar_credenciales_panel)):
    try: return history_notice(aviso_id)
    except LookupError as error: _context_error(error)


@router.post('/contexto-operativo/prueba')
async def prueba_contexto_operativo(body: ContextPreview, usuario: str = Depends(verificar_credenciales_panel)):
    try:
        return await asyncio.to_thread(preview_response,body)
    except Exception:
        logging.getLogger(__name__).exception('No se pudo probar el contexto operativo')
        raise HTTPException(status_code=503,detail='No se pudo generar la prueba. No se envió ningún mensaje ni se activó el aviso.')


@router.get('/version')
def version_instalada_panel(response: Response, usuario: str = Depends(verificar_credenciales_panel)):
    from pathlib import Path
    response.headers['Cache-Control'] = 'no-store'
    return json.loads((Path(__file__).resolve().parents[1] / 'release.json').read_text(encoding='utf-8'))

# Incidencias de la plataforma y credenciales personales de IA.
class IncidenciaNuevaPayload(BaseModel):
    titulo: str = Field(min_length=1, max_length=160)
    descripcion: str = Field(min_length=1, max_length=6000)
    esperado: str = Field(default='', max_length=3000)
    seccion: str = Field(max_length=30)
    tipo: Literal['problema', 'mejora'] = 'problema'
    prioridad: Literal['baja', 'normal', 'alta'] = 'normal'
    captura: str | None = Field(default=None, max_length=540_000)
    contexto: str = Field(default='', max_length=1500)


class IncidenciaCambioPayload(BaseModel):
    revision: int = Field(ge=1)
    estado: Literal['pendiente', 'en_revision', 'resuelta', 'descartada']
    prioridad: Literal['baja', 'normal', 'alta']
    responsable: str | None = Field(default=None, max_length=80)
    nota: str = Field(default='', max_length=4000)


@router.get('/incidencias')
def listar_incidencias_panel(estado: str | None = None, seccion: str | None = None, usuario: str = Depends(verificar_credenciales_panel)):
    from app.services import incidents
    if estado and estado not in incidents.STATES or seccion and seccion not in incidents.SECTIONS:
        raise HTTPException(400, 'Filtro no válido')
    return {'incidencias': incidents.listing(estado, seccion), 'usuarios': sorted(USUARIOS_PANEL), 'limite': 200}


@router.post('/incidencias', status_code=201)
def crear_incidencia_panel(payload: IncidenciaNuevaPayload, usuario: str = Depends(verificar_credenciales_panel)):
    from app.services import incidents
    try:
        return incidents.create(payload.model_dump(), usuario)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/incidencias/{incident_id}')
def obtener_incidencia_panel(incident_id: int, usuario: str = Depends(verificar_credenciales_panel)):
    from app.services import incidents
    try:
        return incidents.get(incident_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.patch('/incidencias/{incident_id}')
def cambiar_incidencia_panel(incident_id: int, payload: IncidenciaCambioPayload, usuario: str = Depends(verificar_credenciales_panel)):
    from app.services import incidents
    try:
        return incidents.update(incident_id, payload.model_dump(), usuario, USUARIOS_PANEL)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


class ConexionIANuevaPayload(BaseModel):
    nombre: str = Field(min_length=1, max_length=80)
    permisos: list[Literal['conversaciones', 'cuentas', 'incidencias', 'operacion']] = Field(min_length=1, max_length=4)


@router.get('/conexiones-ia')
def listar_conexiones_ia(usuario: str = Depends(verificar_credenciales_panel)):
    from app.services import ai_connections
    return {'conexiones': ai_connections.listing(usuario)}


@router.post('/conexiones-ia', status_code=201)
def crear_conexion_ia(payload: ConexionIANuevaPayload, response: Response, usuario: str = Depends(verificar_credenciales_panel)):
    from app.services import ai_connections
    response.headers['Cache-Control'] = 'no-store'
    try:
        return ai_connections.issue(usuario, payload.nombre, payload.permisos)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete('/conexiones-ia/{connection_id}')
def revocar_conexion_ia(connection_id: str, usuario: str = Depends(verificar_credenciales_panel)):
    from app.services import ai_connections
    try:
        ai_connections.revoke(usuario, connection_id)
        return {'ok': True}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
