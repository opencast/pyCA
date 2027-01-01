# -*- coding: utf-8 -*-
'''
    python-capture-agent
    ~~~~~~~~~~~~~~~~~~~~

    :copyright: 2014-2017, Lars Kiesow <lkiesow@uos.de>
    :license: LGPL – see LICENSE for more details.
'''

from pyca.config import config
from pyca.db import get_session, RecordedEvent, Status, Service, ServiceStatus
from pyca.utils import http_request, ingest_endpoints, set_service_status
from pyca.utils import set_service_status_immediate, recording_state
from pyca.utils import update_event_status, terminate
import logging
import pycurl
import random
import sdnotify
import shutil
import time

logger = logging.getLogger(__name__)
notify = sdnotify.SystemdNotifier()


def get_config_params(properties):
    '''Extract the set of configuration parameters from the properties attached
    to the schedule
    '''
    param = []
    wdef = ''
    for prop in properties.split('\n'):
        if prop.startswith('org.opencastproject.workflow.config'):
            key, val = prop.split('=', 1)
            key = key.split('.')[-1]
            param.append((key, val))
        elif prop.startswith('org.opencastproject.workflow.definition'):
            wdef = prop.split('=', 1)[-1]
    return wdef, param


def selected_inputs(event):
    '''Get the inputs a user selected for an event when scheduling it.

    The selection is part of the agent properties attached to the event as
    comma separated list in `capture.device.names`.

    :param event: Recorded event
    :return: List of selected inputs or None if the user did not select any
    '''
    prop = 'org.opencastproject.capture.agent.properties'
    for attachment in event.get_data().get('attach') or []:
        if attachment.get('x-apple-filename') != prop:
            continue
        for line in (attachment.get('data') or '').splitlines():
            if line.startswith('capture.device.names='):
                names = line.split('=', 1)[1].split(',')
                return [name.strip() for name in names if name.strip()] \
                    or None
    return None


def select_tracks(event, tracks):
    '''Choose the tracks to ingest based on the inputs a user selected.

    All tracks are ingested if pyCA does not offer inputs, if the user did not
    select any, or if the selection does not match any recorded track (e.g.
    because the inputs changed after the event was scheduled).

    :param event: Recorded event
    :param tracks: List of (flavor, file) tuples recorded for the event
    :return: List of (flavor, file) tuples to ingest
    '''
    selected = selected_inputs(event) if config('agent', 'inputs') else None
    if not selected:
        return tracks
    chosen = [(flavor, track) for (flavor, track) in tracks
              if flavor in selected]
    if not chosen:
        logger.warning('None of the selected inputs (%s) matches a recorded '
                       'track. Ingesting all tracks.', ', '.join(selected))
        return tracks
    for (flavor, track) in tracks:
        if (flavor, track) not in chosen:
            logger.info('Not adding track (%s -> %s): input not selected',
                        flavor, track)
    return chosen


def create_mediapackage():
    '''Create a new media package, using the first ingest endpoint that
    responds, in the order Opencast returns them.

    :return: Tuple of the ingest endpoint used and the media package
    :raises pycurl.error: If no ingest endpoint responds
    '''
    error = None
    for service_url in ingest_endpoints():
        logger.info('Creating new mediapackage using %s', service_url)
        try:
            return service_url, http_request(
                service_url + '/createMediaPackage', timeout=0)
        except pycurl.error as e:
            logger.warning('Ingest endpoint %s did not respond: %s',
                           service_url, e)
            error = e
    raise error


def ingest(event):
    '''Ingest a finished recording to the Opencast server.
    '''
    # Update status
    set_service_status(Service.INGEST, ServiceStatus.BUSY)
    notify.notify('STATUS=Uploading')
    recording_state(event.uid, 'uploading')
    update_event_status(event, Status.UPLOADING)

    # create mediapackage
    service_url, mediapackage = create_mediapackage()

    # extract workflow_def, workflow_config and add DC catalogs
    prop = 'org.opencastproject.capture.agent.properties'
    dcns = 'http://www.opencastproject.org/xsd/1.0/dublincore/'
    for attachment in event.get_data().get('attach'):
        data = attachment.get('data')
        if attachment.get('x-apple-filename') == prop:
            workflow_def, workflow_config = get_config_params(data)

        # dublin core catalogs
        elif attachment.get('fmttype') == 'application/xml' \
                and dcns in data \
                and config('ingest', 'upload_catalogs'):
            name = attachment.get('x-apple-filename', '').rsplit('.', 1)[0]
            logger.info('Adding %s DC catalog', name)
            fields = [('mediaPackage', mediapackage),
                      ('flavor', 'dublincore/%s' % name),
                      ('dublinCore', data.encode('utf-8'))]
            mediapackage = http_request(service_url + '/addDCCatalog', fields,
                                        timeout=0)

        else:
            logger.info('Not uploading %s', attachment.get('x-apple-filename'))
            continue

    # add track
    for (flavor, track) in select_tracks(event, event.get_tracks()):
        logger.info('Adding track (%s -> %s)', flavor, track)
        track = track.encode('ascii', 'ignore')
        fields = [('mediaPackage', mediapackage), ('flavor', flavor),
                  ('BODY1', (pycurl.FORM_FILE, track))]
        mediapackage = http_request(service_url + '/addTrack', fields,
                                    timeout=0)

    # ingest
    logger.info('Ingest recording')
    fields = [('mediaPackage', mediapackage)]
    if workflow_def:
        fields.append(('workflowDefinitionId', workflow_def))
    if event.uid:
        fields.append(('workflowInstanceId',
                       event.uid.encode('ascii', 'ignore')))
    fields += workflow_config
    mediapackage = http_request(service_url + '/ingest', fields, timeout=0)

    # Update status
    recording_state(event.uid, 'upload_finished')
    update_event_status(event, Status.FINISHED_UPLOADING)
    if config('ingest', 'delete_after_upload'):
        directory = event.directory()
        logger.info("Removing uploaded event directory %s", directory)
        shutil.rmtree(directory)
    notify.notify('STATUS=Running')
    set_service_status_immediate(Service.INGEST, ServiceStatus.IDLE)

    logger.info('Finished ingest')


def safe_start_ingest(event):
    '''Start a capture process but make sure to catch any errors during this
    process, log them but otherwise ignore them.
    '''
    try:
        ingest(event)
    except Exception:
        logger.exception('Something went wrong during the upload')
        # Update state if something went wrong
        recording_state(event.uid, 'upload_error')
        update_event_status(event, Status.FAILED_UPLOADING)
        set_service_status_immediate(Service.INGEST, ServiceStatus.IDLE)


def control_loop():
    '''Main loop of the capture agent, retrieving and checking the schedule as
    well as starting the capture process if necessry.
    '''
    set_service_status_immediate(Service.INGEST, ServiceStatus.IDLE)
    notify.notify('READY=1')
    notify.notify('STATUS=Running')
    while not terminate():
        notify.notify('WATCHDOG=1')
        # Get next recording
        session = get_session()
        event = session.query(RecordedEvent)\
                       .filter(RecordedEvent.status ==
                               Status.FINISHED_RECORDING).first()
        if event:
            # nosec: we do not need a secure random number here
            delay = random.randint(config('ingest', 'delay_min'),  # nosec
                                   config('ingest', 'delay_max'))
            logger.info("Delaying ingest for %s seconds", delay)
            time.sleep(delay)
            safe_start_ingest(event)
        session.close()
        time.sleep(1.0)
    logger.info('Shutting down ingest service')
    set_service_status(Service.INGEST, ServiceStatus.STOPPED)


def run():
    '''Start the capture agent.
    '''

    control_loop()
