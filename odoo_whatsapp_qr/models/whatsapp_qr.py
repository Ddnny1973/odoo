# -*- coding: utf-8 -*-
import json
import logging
import re
import secrets
import socket
import urllib.error
import urllib.parse
import urllib.request

from odoo import api, fields, models

_logger = logging.getLogger(__name__)

# Frases que el JavaScript del portal reconoce como "no hay QR que dibujar" (ver displayQR en la plantilla).
SIN_QR = 'QR no encontrado'

# Nombre provisional de un registro nuevo: al guardar se cambia por wppapi_<id> (ver create).
PROVISIONAL = 'nuevo-'


class ServicioEnPreparacion(ValueError):
    """El contenedor de la cuenta todavía no existe (su nombre no resuelve en la red de Docker): el alta está
    pendiente de la aprobación del dueño (alta-cuenta.sh)."""


class WhatsappQR(models.Model):
    _name = 'whatsapp.qr'
    _description = 'WhatsApp QR vinculación'

    name = fields.Char(
        'Nombre del servicio', required=True, copy=False,
        default=lambda self: f'{PROVISIONAL}{secrets.token_hex(4)}',
        help="Déjalo como viene: al guardar queda wppapi_<id del registro>, que es el nombre del contenedor que "
             "crea alta-cuenta.sh. Solo se escribe a mano para cuentas antiguas (p. ej. wppapi_mb).")
    phone_number = fields.Char('Número de teléfono', required=True)
    user_id = fields.Many2one('res.users', string='Usuario Odoo', required=True)
    fuente = fields.Selection(
        [('api', 'API del contenedor (recomendado)'), ('docker', 'Logs de Docker (legado)')],
        string='Cómo se obtiene el QR', default='api', required=True, groups='base.group_system',
        help="API: Odoo pide el QR por HTTP al contenedor de WhatsApp (GET /qr con token); no necesita "
             "el socket de Docker. Docker (legado): lee los logs del contenedor con el socket de Docker; "
             "solo para contenedores que aun no tienen /qr (p. ej. wppapi_mb) y se puede retirar cuando "
             "todos usen la API.")
    api_url = fields.Char(
        'URL de la API', groups='base.group_system',
        help="Ej.: http://wppapi_ejemplo:3000 (si Odoo y el contenedor comparten red de Docker) o "
             "http://10.0.0.6:8061 (puerto publicado en la red privada). Si se deja vacío se usa "
             "http://<nombre del servicio>:3000.")
    api_token = fields.Char(
        'Token de la API', groups='base.group_system',
        help="Mismo valor que WPP_QR_TOKEN del contenedor de WhatsApp. Sin token no se entrega ningún QR. "
             "En una cuenta nueva se genera solo al guardar y alta-cuenta.sh lo pasa al contenedor.")
    acceso_mcp_id = fields.Integer(
        'Acceso MCP (id)', groups='base.group_system', copy=False,
        help="Id del acceso de esta cuenta en la tabla mcp_accesos del MCP de WhatsApp. No se escribe a mano: "
             "lo llena alta-cuenta.sh (crea el acceso sin que nadie vea el token) y el usuario genera su token "
             "desde el portal. Cada vez que lo regenera, este valor pasa a ser el id del acceso nuevo (el "
             "anterior queda revocado). Un id equivocado daría al usuario acceso a otra cuenta.")
    mcp_ultima_rotacion = fields.Datetime(
        'Última rotación del token MCP', groups='base.group_system', readonly=True, copy=False)
    # Calculados al leer (no se guardan): el QR y el estado nunca quedan en la base de datos de Odoo.
    qr_code = fields.Text('QR Code', compute='_compute_qr_code')
    logs_preview = fields.Text('Estado de la sesión', compute='_compute_logs_preview')

    _sql_constraints = [
        ('unique_phone', 'unique(phone_number)', 'El número de teléfono no puede repetirse.'),
        ('unique_service', 'unique(name)', 'El nombre del servicio no puede repetirse.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        """Alta de una cuenta nueva: con el nombre provisional, el registro queda como wppapi_<id>, con
        URL http://wppapi_<id>:3000 y un token de QR aleatorio. Odoo no despliega nada: el contenedor lo crea el
        dueño con alta-cuenta.sh <id>, que lee estos datos. Lo que el administrador escriba a mano se respeta."""
        for vals in vals_list:
            if (vals.get('fuente') or 'api') == 'api' and not vals.get('api_token'):
                vals['api_token'] = secrets.token_hex(32)
        records = super().create(vals_list)
        for rec in records.sudo():
            if not rec.name.startswith(PROVISIONAL):
                continue
            nombre = f'wppapi_{rec.id}'
            cambios = {'name': nombre}
            if rec.fuente == 'api' and not rec.api_url:
                cambios['api_url'] = f'http://{nombre}:3000'
            rec.write(cambios)
        return records

    def _compute_qr_code(self):
        for record in self:
            record.qr_code = record._get_qr()

    def _compute_logs_preview(self):
        for record in self:
            record.logs_preview = record._get_estado()

    def action_show_logs(self):
        # Refresca el estado en pantalla (los campos se calculan al leer).
        return True

    def action_update_qr(self):
        return True

    # ------------------------------------------------------------------ modo API (recomendado)
    def _consultar_api(self):
        """GET /qr del contenedor. Devuelve el JSON o lanza ValueError con un mensaje legible."""
        self.ensure_one()
        base = (self.api_url or f'http://{self.name}:3000').rstrip('/')
        if not base.startswith(('http://', 'https://')):
            raise ValueError('La URL de la API debe empezar por http:// o https://')
        if not self.api_token:
            raise ValueError('Falta el token de la API (lo configura el administrador).')
        req = urllib.request.Request(f'{base}/qr', headers={'x-wpp-token': self.api_token})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise ValueError('El token no coincide con el del contenedor.')
            if e.code == 503:
                raise ValueError('El contenedor no tiene configurado WPP_QR_TOKEN.')
            raise ValueError(f'El contenedor respondió {e.code}.')
        except urllib.error.URLError as e:
            if isinstance(e.reason, socket.gaierror):
                # El nombre del contenedor no existe en la red: el alta aún no se aprobó (o falta la red wpp_net).
                _logger.info('whatsapp.qr %s: el contenedor no resuelve (%s); servicio en preparación', self.name, e)
                raise ServicioEnPreparacion('Servicio en preparación.')
            _logger.warning('whatsapp.qr %s: no se pudo consultar la API: %s', self.name, e)
            raise ValueError('No se pudo conectar con el contenedor (¿está encendido y en la misma red?).')
        except Exception as e:  # noqa: BLE001
            _logger.warning('whatsapp.qr %s: no se pudo consultar la API: %s', self.name, e)
            raise ValueError('No se pudo conectar con el contenedor (¿está encendido y en la misma red?).')

    # ------------------------------------------------------------------ token del MCP (conexión con Claude)
    def _mcp_config(self):
        """Parámetros del sistema (solo los lee un administrador; el portal los usa con sudo en el servidor):
        whatsapp_qr.mcp_public_url  URL pública del conector que se muestra al usuario.
        whatsapp_qr.mcp_rotar_url   endpoint de rotación del MCP (red privada, nunca internet).
        whatsapp_qr.mcp_admin_token mismo valor que ADMIN_ROTATE_TOKEN del MCP."""
        icp = self.env['ir.config_parameter'].sudo()
        return {
            'mcp_url': icp.get_param('whatsapp_qr.mcp_public_url')
                       or 'https://mcp-whatsapp.gestorconsultoria.com.co/mcp',
            'rotar_url': icp.get_param('whatsapp_qr.mcp_rotar_url') or 'http://10.0.0.6:8044/admin/rotar-acceso',
            'admin_token': icp.get_param('whatsapp_qr.mcp_admin_token') or '',
        }

    def _rotar_token_mcp(self):
        """Pide al MCP un token nuevo para el acceso de esta cuenta y revoca el anterior. Devuelve el token
        nuevo (en claro, una sola vez: en el MCP solo queda su hash). Lanza ValueError con un mensaje legible.
        Debe llamarse sobre un registro que ya se comprobó que es del usuario (ver el controlador)."""
        self.ensure_one()
        cfg = self._mcp_config()
        if not self.acceso_mcp_id:
            raise ValueError('El acceso al MCP se activa junto con tu servicio de WhatsApp; todavía está en preparación.')
        if len(cfg['admin_token']) < 32:
            raise ValueError('La rotación de tokens aún no está configurada. Avisa al administrador.')
        ultima = self.mcp_ultima_rotacion
        if ultima and (fields.Datetime.now() - ultima).total_seconds() < 20:
            raise ValueError('Espera unos segundos antes de generar otro token.')
        req = urllib.request.Request(
            cfg['rotar_url'], data=json.dumps({'acceso_id': self.acceso_mcp_id}).encode(), method='POST',
            headers={'Content-Type': 'application/json', 'X-Admin-Token': cfg['admin_token']})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                datos = json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise ValueError('Tu acceso ya estaba revocado o no existe. Pídele al administrador que lo recree.')
            if e.code in (401, 503):
                raise ValueError('La rotación no está bien configurada en el servidor. Avisa al administrador.')
            raise ValueError(f'El servicio respondió {e.code}.')
        except Exception as e:  # noqa: BLE001
            _logger.warning('whatsapp.qr %s: no se pudo rotar el token MCP: %s', self.name, e)
            raise ValueError('No se pudo conectar con el servicio MCP.')
        self.write({'acceso_mcp_id': datos['nuevo_id'], 'mcp_ultima_rotacion': fields.Datetime.now()})
        _logger.info('whatsapp.qr %s: token MCP rotado (acceso nuevo %s)', self.name, datos['nuevo_id'])
        return datos['token']

    # ------------------------------------------------------------------ privacidad: qué chats se guardan (portal)
    # Odoo no habla con la base de WhatsApp: llama a los endpoints /admin/cuenta/* del servidor MCP con el mismo
    # secreto que la rotación de tokens (whatsapp_qr.mcp_admin_token). La CUENTA sale siempre de este registro
    # (nombre del servicio), nunca de lo que mande el navegador; el controlador ya comprobó que es del usuario.
    def _cuenta_mcp(self):
        """session_id de la cuenta en la base de WhatsApp: lo que va después de «wppapi_» en el nombre del servicio."""
        self.ensure_one()
        nombre = self.name or ''
        if not nombre.startswith('wppapi_') or len(nombre) <= len('wppapi_'):
            raise ValueError('Esta opción solo está disponible para servicios con nombre wppapi_<id>.')
        return nombre[len('wppapi_'):]

    def _admin_cuenta(self, ruta, datos=None, consulta=None, timeout=15):
        """GET (datos=None) o POST a /admin/cuenta/<ruta> del MCP. Devuelve el JSON o lanza ValueError legible."""
        self.ensure_one()
        cfg = self._mcp_config()
        if len(cfg['admin_token']) < 32:
            raise ValueError('Esta opción aún no está configurada. Avisa al administrador.')
        base = cfg['rotar_url'].rsplit('/admin/', 1)[0] + '/admin/cuenta'
        cuenta = self._cuenta_mcp()
        cabeceras = {'X-Admin-Token': cfg['admin_token']}
        if datos is None:
            qs = urllib.parse.urlencode({'cuenta': cuenta, **(consulta or {})})
            req = urllib.request.Request(f'{base}/{ruta}?{qs}', headers=cabeceras)
        else:
            req = urllib.request.Request(
                f'{base}/{ruta}', data=json.dumps({'cuenta': cuenta, **datos}).encode(), method='POST',
                headers={**cabeceras, 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                mensaje = json.loads(e.read()).get('error')
            except Exception:  # noqa: BLE001
                mensaje = None
            if e.code == 401:
                raise ValueError('La conexión con el servicio no está bien configurada. Avisa al administrador.')
            if e.code == 404:
                raise ValueError('Tu servicio todavía no está activo para esta opción.')
            if e.code in (502, 503) and mensaje:
                raise ValueError(mensaje[:1].upper() + mensaje[1:] + '.')
            raise ValueError(f'El servicio respondió {e.code}.')
        except Exception as e:  # noqa: BLE001
            _logger.warning('whatsapp.qr %s: no se pudo llamar a /admin/cuenta/%s: %s', self.name, ruta, e)
            raise ValueError('No se pudo conectar con el servicio.')

    def _privacidad_chats(self, dias=30):
        """Chats activos en los últimos `dias` (en vivo desde WhatsApp) con su política y los dos modos de la cuenta."""
        return self._admin_cuenta('chats', consulta={'dias': dias, 'limite': 200}, timeout=100)

    def _privacidad_modo(self, modo):
        if modo not in ('todo', 'lista_blanca'):
            raise ValueError('Modo no válido.')
        return self._admin_cuenta('modo-guardado', datos={'modo': modo})

    def _privacidad_respuestas(self, modo):
        if modo not in ('mismo_chat', 'chat_propio', 'ninguno'):
            raise ValueError('Opción no válida.')
        return self._admin_cuenta('respuestas', datos={'modo': modo})

    def _privacidad_chat(self, chat_id, modo, nombre=None, es_grupo=False):
        if modo not in ('completo', 'solo_metadatos', 'ignorar'):
            raise ValueError('Opción no válida.')
        if not chat_id:
            raise ValueError('Falta el chat.')
        return self._admin_cuenta('chat', datos={
            'chat_id': chat_id, 'modo': modo, 'nombre': (nombre or '')[:200], 'es_grupo': bool(es_grupo)})

    # ------------------------------------------------------------------ interfaz usada por el portal
    def _get_qr(self):
        """Texto que entiende el portal: data URL PNG, bloque ASCII o un aviso que empieza por
        'QR no encontrado' / 'Error'."""
        self.ensure_one()
        if self.fuente == 'api':
            try:
                datos = self._consultar_api()
            except ServicioEnPreparacion:
                return f'{SIN_QR}: el servicio está en preparación.'
            except ValueError as e:
                return f'Error: {e}'
            if datos.get('estado') == 'listo':
                return f'{SIN_QR}: la sesión ya está vinculada.'
            return datos.get('qr') or f'{SIN_QR}. Espera unos segundos y actualiza.'
        return self._get_qr_from_logs()

    def _get_estado(self):
        """Resumen de estado para mostrar (sin logs del contenedor en modo API: los logs de wppapi
        incluyen nombres y el inicio de los mensajes)."""
        self.ensure_one()
        if self.fuente == 'api':
            try:
                d = self._consultar_api()
            except ServicioEnPreparacion:
                return ('Estado: Servicio en preparación.\n'
                        'Tu WhatsApp todavía se está activando. Cuando esté listo, aquí aparecerá el código QR '
                        'para vincularlo. Vuelve a entrar más tarde o pulsa «Actualizar estado».')
            except ValueError as e:
                return f'Error: {e}'
            textos = {
                'listo': 'Sesión vinculada y lista.',
                'esperando_qr': 'Esperando que escanees el QR (se renueva solo cada ~20 s).',
                'iniciando': 'El servicio está iniciando; espera unos segundos.',
            }
            lineas = [f"Estado: {textos.get(d.get('estado'), d.get('estado'))}"]
            if d.get('qr_emitido'):
                lineas.append(f"Último QR emitido: {d['qr_emitido']}")
            return '\n'.join(lineas)
        return self._get_logs_without_qr()

    # ------------------------------------------------------------------ modo Docker (legado)
    def _contenedor_docker(self):
        import docker  # solo si hay registros en modo legado
        return docker.from_env().containers.get(self.name)

    def _get_qr_from_logs(self):
        try:
            logs = self._contenedor_docker().logs(tail=200).decode('utf-8')

            match = re.search(r'(data:image\/png;base64,[A-Za-z0-9+/=]+)', logs)
            if match:
                return match.group(1)

            # Bloques QR ASCII: líneas con muchos caracteres de bloque; se devuelve el último (más reciente)
            qr_blocks, current_block = [], []
            for line in logs.split('\n'):
                qr_char_count = sum(line.count(c) for c in '█▀▄▁▂▓')
                if qr_char_count > 10:
                    current_block.append(line)
                else:
                    if current_block and len(current_block) > 15:
                        qr_blocks.append('\n'.join(current_block))
                    current_block = []
            if current_block and len(current_block) > 15:
                qr_blocks.append('\n'.join(current_block))
            if qr_blocks:
                last_qr = qr_blocks[-1].strip()
                if last_qr:
                    return last_qr
            return f'{SIN_QR}. Espera unos segundos y actualiza.'
        except Exception as e:  # noqa: BLE001
            return f'Error: {e}'

    def _get_logs_without_qr(self):
        """Logs del contenedor sin los bloques de QR ASCII (solo modo legado)."""
        try:
            logs = self._contenedor_docker().logs(tail=80).decode('utf-8')
            filtered_lines, skip_count = [], 0
            for line in logs.split('\n'):
                if sum(line.count(c) for c in '█▀▄▓') > 10:
                    skip_count = 30
                    continue
                if skip_count > 0:
                    skip_count -= 1
                    continue
                filtered_lines.append(line)
            return '\n'.join(filtered_lines[-40:])
        except Exception as e:  # noqa: BLE001
            return f'Error obteniendo logs: {e}'
