# -*- coding: utf-8 -*-
'''
    python-capture-agent
    ~~~~~~~~~~~~~~~~~~~~

    :copyright: 2014-2017, Lars Kiesow <lkiesow@uos.de>
    :license: LGPL – see LICENSE for more details.
'''

from pyca.config import config
from pyca import db
from datetime import datetime
from dateutil.tz import tzutc
import errno
import importlib.metadata
import json
import logging
import os
import os.path
import platform
import pycurl
import time
from io import BytesIO as bio
from urllib.parse import quote as urlquote


logger = logging.getLogger(__name__)


def _curl(url, timeout=None, headers=None):
    '''Prepare a curl handle with the configured connection and
    authentication settings.

    :param url: URL to request
    :param timeout: Timeout for the whole request in seconds. Uses the
                    configured timeout if None.
    :param headers: Additional HTTP headers
    :return: Configured curl handle
    '''
    logger.debug('Requesting URL: %s', url)
    curl = pycurl.Curl()
    curl.setopt(curl.URL, url.encode('ascii', 'ignore'))

    # Use cookies if configured
    if config('server', 'cookiefile'):
        curl.setopt(curl.COOKIEJAR, config('server', 'cookiefile'))
        curl.setopt(curl.COOKIEFILE, config('server', 'cookiefile'))

    # More verbose curl calls in debug mode
    if logger.getEffectiveLevel() == logging.DEBUG:
        curl.setopt(pycurl.VERBOSE, True)

    # Disable HTTPS verification methods if insecure is set
    if config('server', 'insecure'):
        curl.setopt(curl.SSL_VERIFYPEER, 0)
        curl.setopt(curl.SSL_VERIFYHOST, 0)

    if config('server', 'certificate'):
        # Make sure verification methods are turned on
        curl.setopt(curl.SSL_VERIFYPEER, 1)
        curl.setopt(curl.SSL_VERIFYHOST, 2)
        # Import your certificates
        curl.setopt(pycurl.CAINFO, config('server', 'certificate'))

    if config('ingest', 'upload_rate') > 0:
        curl.setopt(
            curl.MAX_SEND_SPEED_LARGE,
            config('ingest', 'upload_rate'))

    curl.setopt(curl.CONNECTTIMEOUT, config('http', 'connection_timeout'))
    if timeout is not None:
        curl.setopt(curl.TIMEOUT, timeout)
    else:
        curl.setopt(curl.TIMEOUT, config('http', 'timeout'))

    headers = list(headers or [])
    logger.debug('Using authentication method %s',
                 config('server')['auth_method'])
    if config('server')['auth_method'] == 'digest':
        headers.append('X-Requested-Auth: Digest')
        curl.setopt(pycurl.HTTPAUTH, pycurl.HTTPAUTH_DIGEST)
    if headers:
        curl.setopt(curl.HTTPHEADER, headers)
    curl.setopt(pycurl.USERPWD, ':'.join([config('server', 'username'),
                                          config('server', 'password')]))
    curl.setopt(curl.FOLLOWLOCATION, True)
    return curl


def http_request(url, post_data=None, timeout=None):
    '''Make an HTTP request to a given URL with optional parameters.
    '''
    buf = bio()
    curl = _curl(url, timeout)
    if post_data:
        curl.setopt(curl.HTTPPOST, post_data)
    curl.setopt(curl.WRITEFUNCTION, buf.write)
    curl.setopt(curl.FAILONERROR, True)
    curl.perform()
    curl.close()
    result = buf.getvalue()
    buf.close()
    return result


def http_json_request(url, data=None, method=None, timeout=None):
    '''Make an HTTP request which sends and receives JSON, like the CA API
    2.x endpoints expect.

    Unlike :func:`http_request`, HTTP error codes do not raise an exception,
    since they carry meaning (e.g. 409 if an agent is already registered).
    Connection problems still raise a pycurl.error.

    :param url: URL to request
    :param data: Data to send as JSON body. Sends a POST request if not None.
    :param method: HTTP method to use instead of GET or POST, e.g. PUT
    :param timeout: Timeout for the whole request in seconds
    :return: Tuple of HTTP status code and response body
    '''
    buf = bio()
    headers = ['Accept: application/json']
    if data is not None:
        headers.append('Content-Type: application/json')
    curl = _curl(url, timeout, headers)
    if data is not None:
        curl.setopt(curl.POSTFIELDS, json.dumps(data).encode('utf-8'))
    if method:
        curl.setopt(curl.CUSTOMREQUEST, method)
    curl.setopt(curl.WRITEFUNCTION, buf.write)
    curl.perform()
    code = curl.getinfo(curl.RESPONSE_CODE)
    curl.close()
    result = buf.getvalue()
    buf.close()
    return code, result


def get_service(service_type):
    '''Get available service endpoints for a given service type from the
    Opencast ServiceRegistry.
    '''
    override = config('server', 'service_overrides', service_type)
    if override:
        logger.info('Overriding endpoint for %s: %s', service_type, override)
        return [override]

    # Get available services from Opencast
    endpoint = '/services/available.json?serviceType=' + str(service_type)
    url = config('server', 'url') + endpoint
    response = http_request(url).decode('utf-8')
    services = json.loads(response).get('services', {}).get('service', [])
    services = ensurelist(services)
    endpoints = [service['host'] + service['path'] for service in services
                 if service['online'] and service['active']]
    for endpoint in endpoints:
        logger.info(u'Endpoint for %s: %s', service_type, endpoint)
    return endpoints


def timestamp():
    '''Get current unix timestamp
    '''
    return int(datetime.now(tzutc()).timestamp())


def try_mkdir(directory):
    '''Try to create a directory. Pass without error if it already exists.
    '''
    try:
        os.mkdir(directory)
    except OSError as err:
        if err.errno != errno.EEXIST:
            raise err


def service(service_name, force_update=False):
    '''Get the location of a given service from Opencast and add it to the
    current configuration.

    :param service_name: Name of the service type to request locations for
    :param force_update: Force an update, possibly wait for a service to
                         become available if none is available right now.
    :return: List of service locations
    '''
    service_id = f'org.opencastproject.{service_name}'
    service_url = config('services', service_id)
    logger.debug('Cached service URLs for %s: %s', service_name, service_url)
    if service_url and not force_update:
        return service_url

    # Get service from Opencast server
    config('services')[service_id] = []
    while not config('services', service_id) and not terminate():
        try:
            config('services')[service_id] = get_service(service_id)
            logger.debug('Updates service URL for %s: %s',
                         service_name,
                         config('services', service_id))
        except pycurl.error:
            logger.exception('Could not get %s endpoint. Retry in 5s',
                             service_name)
            time.sleep(5.0)
    return config('services', service_id)


def ensurelist(x):
    '''Ensure an element is a list.'''
    return x if type(x) is list else [x]


def agent_version():
    '''Get the version of pyCA, used as firmware revision of the agent.
    '''
    try:
        return importlib.metadata.version('pyca')
    except importlib.metadata.PackageNotFoundError:
        return 'unknown'


def agent_configuration():
    '''Build the CA API 2.x agent configuration which describes the agent
    and its capabilities to Opencast.

    Optional keys are only sent if there is something to send, since Opencast
    rejects empty lists. Stream configurations, camera positions and content
    configurations are not supported by pyCA and therefore never sent.

    :return: Dictionary of configuration keys and values
    '''
    cfg = {
        # Opencast only treats agents asking for it as CA API 2.x agents
        'opencast.agent.version': '2',
        'vendor.name': config('agent', 'vendor_name'),
        'vendor.model': config('agent', 'vendor_model'),
        'vendor.hardware': config('agent', 'vendor_hardware')
        or platform.machine() or 'unknown',
        'vendor.firmware': config('agent', 'vendor_firmware')
        or agent_version(),
        # pyCA records to local storage and ingests afterwards. It cannot
        # wait for a manual start.
        'capture.local.capable': 'true',
        'capture.local.canstartpaused': 'false',
        'capture.stream.capable': 'false',
    }
    if config('ui', 'url'):
        cfg['address'] = config('ui', 'url')
    if config('agent', 'inputs'):
        cfg['capture.device.names'] = list(config('agent', 'inputs'))
    return cfg


def agent_service():
    '''Get the location of the CA API 2.x endpoints.

    :return: Location of the capture agent service or None if Opencast does
             not offer it
    '''
    endpoints = service('capture.agent')
    if not endpoints:
        logger.warning('Missing endpoint of the capture agent service. Does '
                       'your Opencast support CA API 2.x?')
        return None
    return endpoints[0]


# Whether Opencast knows this agent and its current configuration
_registered = False


def register_ca(status='idle'):
    '''Register this capture agent at Opencast with its configuration, if
    that has not happened yet, and send the current agent state.

    :param status: Current status of the capture agent
    '''
    global _registered
    # If this is a backup CA we don't tell the Opencast core that we are
    # here.  We will just run silently in the background:
    if config('agent', 'backup_mode'):
        return
    endpoint = agent_service()
    if not endpoint:
        return
    name = urlquote(config('agent', 'name').encode('utf-8'), safe='')

    if not _registered:
        _registered = send_agent_configuration(endpoint, name)
        if not _registered:
            return

    try:
        code, body = http_json_request(f'{endpoint}/agent/{name}/state',
                                       {'state': status})
    except pycurl.error as e:
        logger.warning('Could not set agent state to %s: %s', status, e)
        return
    # Opencast answers 304 if the state did not change
    if code not in (200, 304):
        logger.warning('Could not set agent state to %s (HTTP %i): %s',
                       status, code, body.decode('utf-8', 'replace'))
        # Opencast may not know this agent anymore. Register again next time.
        _registered = False


def send_agent_configuration(endpoint, name):
    '''Register this agent with its configuration at Opencast. If Opencast
    knows the agent already, e.g. from an earlier start, its configuration
    is updated instead.

    :param endpoint: Location of the capture agent service
    :param name: URL quoted name of this agent
    :return: True if Opencast accepted the configuration
    '''
    cfg = agent_configuration()
    try:
        code, body = http_json_request(f'{endpoint}/register/{name}', cfg)
        if code == 409:
            code, body = http_json_request(
                f'{endpoint}/agent/{name}/configuration', cfg, method='PUT')
    except pycurl.error as e:
        logger.warning('Could not send agent configuration: %s', e)
        return False
    if code != 200:
        logger.error('Opencast rejected the agent configuration (HTTP %i): %s',
                     code, body.decode('utf-8', 'replace'))
        return False
    logger.info('Sent agent configuration to Opencast')
    check_agent_version(endpoint, name)
    return True


def check_agent_version(endpoint, name):
    '''Verify that Opencast registered this agent as a CA API 2.x agent and
    log a warning if it did not. Opencast reports the version it assigned in
    the agent configuration under the key `opencast.agent.version`.

    :param endpoint: Location of the capture agent service
    :param name: URL quoted name of this agent
    '''
    try:
        code, body = http_json_request(
            f'{endpoint}/agent/{name}/configuration')
        version = json.loads(body.decode('utf-8')).get(
            'opencast.agent.version') if code == 200 else None
    except (pycurl.error, ValueError, AttributeError) as e:
        logger.debug('Could not verify agent version: %s', e)
        return
    if str(version) == '2':
        logger.info('Opencast registered this agent as CA API 2.x agent')
    else:
        logger.warning('Opencast did not register this agent as CA API 2.x '
                       'agent (reported version: %s)', version)


def ingest_endpoints():
    '''Get the ingest endpoints to use, in the order Opencast returns them.
    The CA API 2.x requires agents to request them before every ingest.

    :return: List of ingest endpoints
    :raises RuntimeError: If Opencast does not provide any ingest endpoint
    '''
    override = config('server', 'service_overrides',
                      'org.opencastproject.ingest')
    if override:
        logger.info('Overriding ingest endpoint: %s', override)
        return [override]
    endpoint = agent_service()
    if not endpoint:
        raise RuntimeError('Cannot get ingest endpoints')
    code, body = http_json_request(f'{endpoint}/endpoints')
    try:
        endpoints = json.loads(body.decode('utf-8'))\
            .get('org.opencastproject.ingest') if code == 200 else None
    except (ValueError, AttributeError):
        endpoints = None
    if not endpoints:
        raise RuntimeError('Opencast did not provide ingest endpoints '
                           f'(HTTP {code})')
    return endpoints


def recording_state(recording_id, status):
    '''Send the state of the current recording to Opencast.

    :param recording_id: ID of the current recording
    :param status: Status of the recording
    '''
    # If this is a backup CA we do not update the recording state since the
    # actual CA does that and we want to interfere.  We will just run silently
    # in the background:
    if config('agent', 'backup_mode'):
        return
    endpoint = agent_service()
    if not endpoint:
        return
    url = f'{endpoint}/recording/{urlquote(recording_id, safe="")}/state'
    try:
        code, body = http_json_request(url, {'state': status})
    except pycurl.error as e:
        logger.warning('Could not set recording state to %s: %s', status, e)
        return
    if code == 200:
        logger.info('Set recording state of %s to %s', recording_id, status)
    else:
        logger.warning('Could not set recording state to %s (HTTP %i): %s',
                       status, code, body.decode('utf-8', 'replace'))


@db.with_session
def update_event_status(dbs, event, status):
    '''Update the status of a particular event in the database.
    '''
    dbs.query(db.RecordedEvent).filter(db.RecordedEvent.start == event.start)\
                               .update({'status': status})
    event.status = status
    dbs.commit()


@db.with_session
def set_service_status(dbs, service, status):
    '''Update the status of a particular service in the database.
    '''
    srv = db.ServiceStates()
    srv.type = service
    srv.status = status

    dbs.merge(srv)
    dbs.commit()


def set_service_status_immediate(service, status):
    '''Update the status of a particular service in the database and send an
    immediate signal to Opencast.
    '''
    set_service_status(service, status)
    update_agent_state()


@db.with_session
def get_service_status(dbs, service):
    '''Update the status of a particular service in the database.
    '''
    srvs = dbs.query(db.ServiceStates).filter(db.ServiceStates.type == service)

    if srvs.count():
        return srvs[0].status

    return db.ServiceStatus.STOPPED


def update_agent_state():
    '''Update the current agent state in opencast.
    '''
    status = 'idle'

    # Determine reported agent state with priority list
    if get_service_status(db.Service.SCHEDULE) == db.ServiceStatus.STOPPED:
        status = 'offline'
    elif get_service_status(db.Service.CAPTURE) == db.ServiceStatus.BUSY:
        status = 'capturing'
    elif get_service_status(db.Service.INGEST) == db.ServiceStatus.BUSY:
        status = 'uploading'

    register_ca(status=status)


def terminate(shutdown=None):
    '''Mark process as to be terminated.
    '''
    global _terminate
    if shutdown is not None:
        _terminate = shutdown
    return '_terminate' in globals() and _terminate
