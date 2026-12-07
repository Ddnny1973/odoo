from odoo import http
from odoo.http import request


class WhatsappQRPortal(http.Controller):
    """Portal /my/whatsapp_qr: cada usuario ve solo los servicios de WhatsApp que son suyos."""

    def _mi_servicio(self, qr_id):
        """Registro del usuario actual o un recordset vacío. Se usa sudo() solo para poder leer los
        campos de conexión (token) en el servidor; la pertenencia se comprueba aquí y además por la
        regla de registro de whatsapp.qr."""
        qr = request.env['whatsapp.qr'].sudo().browse(qr_id).exists()
        if not qr or qr.user_id.id != request.env.user.id:
            return request.env['whatsapp.qr'].sudo().browse()
        return qr

    @http.route(['/my/whatsapp_qr'], type='http', auth='user', website=True)
    def portal_whatsapp_qr(self, **kw):
        qr_records = request.env['whatsapp.qr'].sudo().search([('user_id', '=', request.env.user.id)])
        return request.render('odoo_whatsapp_qr.portal_whatsapp_qr_list', {
            'qr_records': qr_records,
        })

    @http.route(['/my/whatsapp_qr/<int:qr_id>'], type='http', auth='user', website=True)
    def portal_whatsapp_qr_detail(self, qr_id, **kw):
        qr = self._mi_servicio(qr_id)
        if not qr:
            return request.not_found()
        return request.render('odoo_whatsapp_qr.portal_whatsapp_qr_detail', {
            'qr': qr,
            'qr_code': qr._get_qr(),
            'estado': qr._get_estado(),
            'tiene_acceso_mcp': bool(qr.acceso_mcp_id),
            'mcp_url': qr._mcp_config()['mcp_url'],
            'privacidad_disponible': (qr.fuente == 'api' and (qr.name or '').startswith('wppapi_')),
        })

    # ---- Privacidad: qué chats se guardan y dónde se devuelve la transcripción ----
    # La cuenta sale del registro del usuario (_mi_servicio), nunca de la petición.
    def _privacidad(self, qr_id, accion):
        qr = self._mi_servicio(qr_id)
        if not qr:
            return {'error': 'No autorizado'}
        try:
            return accion(qr)
        except ValueError as e:
            return {'error': str(e)}

    @http.route(['/my/whatsapp_qr/<int:qr_id>/privacidad'], type='json', auth='user', website=True)
    def portal_whatsapp_qr_privacidad(self, qr_id, **kw):
        return self._privacidad(qr_id, lambda qr: qr._privacidad_chats())

    @http.route(['/my/whatsapp_qr/<int:qr_id>/privacidad/modo'], type='json', auth='user', website=True)
    def portal_whatsapp_qr_privacidad_modo(self, qr_id, modo=None, **kw):
        return self._privacidad(qr_id, lambda qr: qr._privacidad_modo(str(modo or '')))

    @http.route(['/my/whatsapp_qr/<int:qr_id>/privacidad/respuestas'], type='json', auth='user', website=True)
    def portal_whatsapp_qr_privacidad_respuestas(self, qr_id, modo=None, **kw):
        return self._privacidad(qr_id, lambda qr: qr._privacidad_respuestas(str(modo or '')))

    @http.route(['/my/whatsapp_qr/<int:qr_id>/privacidad/chat'], type='json', auth='user', website=True)
    def portal_whatsapp_qr_privacidad_chat(self, qr_id, chat_id=None, modo=None, nombre=None, es_grupo=False, **kw):
        return self._privacidad(qr_id, lambda qr: qr._privacidad_chat(
            str(chat_id or ''), str(modo or ''), str(nombre or ''), bool(es_grupo)))

    @http.route(['/my/whatsapp_qr/<int:qr_id>/rotar_token'], type='json', auth='user', website=True)
    def portal_whatsapp_qr_rotar_token(self, qr_id, **kw):
        """Genera un token nuevo del MCP para la cuenta del usuario (y revoca el anterior). La cuenta sale del
        registro del usuario, nunca de la petición."""
        qr = self._mi_servicio(qr_id)
        if not qr:
            return {'error': 'No autorizado'}
        try:
            token = qr._rotar_token_mcp()
        except ValueError as e:
            return {'error': str(e)}
        return {'token': token, 'mcp_url': qr._mcp_config()['mcp_url']}

    @http.route(['/my/whatsapp_qr/<int:qr_id>/update_qr'], type='json', auth='user', website=True)
    def portal_whatsapp_qr_update_qr(self, qr_id, **kw):
        qr = self._mi_servicio(qr_id)
        if not qr:
            return {'error': 'No autorizado'}
        return {'qr_code': qr._get_qr(), 'logs': qr._get_estado()}

    @http.route(['/my/whatsapp_qr/<int:qr_id>/update_logs'], type='json', auth='user', website=True)
    def portal_whatsapp_qr_update_logs(self, qr_id, **kw):
        qr = self._mi_servicio(qr_id)
        if not qr:
            return {'error': 'No autorizado'}
        return {'logs': qr._get_estado()}
