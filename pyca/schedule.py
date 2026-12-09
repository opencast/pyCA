# -*- coding: utf-8 -*-
'''
    python-capture-agent
    ~~~~~~~~~~~~~~~~~~~~

    :copyright: 2014-2017, Lars Kiesow <lkiesow@uos.de>
    :license: LGPL – see LICENSE for more details.
'''

from pyca.utils import http_request, agent_service, timestamp, terminate, \
                       set_service_status_immediate
from pyca.config import config
from pyca.db import get_session, UpcomingEvent, Service, ServiceStatus, \
    UpstreamState, with_session
from datetime import datetime
import json
import logging
import pycurl
import sdnotify
import time
from urllib.parse import urlencode

logger = logging.getLogger(__name__)
notify = sdnotify.SystemdNotifier()


# Name under which pyCA stores the agent properties of an event, like
# Opencast attached them to events in the iCalendar of CA API 1.x
PROPERTIES = 'org.opencastproject.capture.agent.properties'

# Events not recorded on purpose. Logged only once.
_not_recorded = set()


def parse_calendar(calendar, agent_id):
    '''Convert the events of an Opencast CA API 2.x calendar to the
    structure pyCA stores for each event: start and end as Unix timestamps,
    uid, title, and the agent properties as well as the episode metadata as
    attachments.

    :param calendar: Calendar as returned by Opencast, requested with
                     timestamps
    :param agent_id: Name of this agent. Events of other agents are ignored.
    :return: List of events
    '''
    events = []
    for entry in calendar:
        data = entry.get('data') or {}
        if data.get('agentId') != agent_id:
            logger.warning('Ignoring event %s of agent %s',
                           data.get('eventId'), data.get('agentId'))
            continue
        properties = data.get('agentConfig') or {}
        attachments = [{
            'fmttype': 'application/text',
            'x-apple-filename': PROPERTIES,
            'data': '\n'.join(f'{key}={value}'
                              for key, value in properties.items()),
        }]
        if entry.get('episode-dublincore'):
            attachments.append({
                'fmttype': 'application/xml',
                'x-apple-filename': 'episode.xml',
                'data': entry['episode-dublincore'],
            })
        events.append({
            'uid': data['eventId'],
            'dtstart': int(data['startDate']) // 1000,
            'dtend': int(data['endDate']) // 1000,
            'summary': properties.get('event.title'),
            'attach': attachments,
        })
    return events


def records_locally(event):
    '''Check if an event is to be recorded. pyCA can only record locally, so
    it records unless local capture is disabled for the event.

    pyCA cannot wait for a manual start. If the event asks for that
    (capture.local.autostart=false), it is recorded right away.

    :param event: Event as returned by :func:`parse_calendar`
    :return: True if the event is to be recorded
    '''
    properties = event['attach'][0]['data'].split('\n')
    if 'capture.local.enable=false' not in properties:
        return True
    if event['uid'] not in _not_recorded:
        _not_recorded.add(event['uid'])
        logger.info('Not recording event %s: local capture is disabled for '
                    'it', event['uid'])
    return False


@with_session
def get_schedule(db):
    '''Try to load the schedule from Opencast and store it in the database.
    '''
    endpoint = agent_service()
    if not endpoint:
        return
    agent_id = config('agent', 'name')
    params = {'agentId': agent_id.encode('utf8'), 'timestamp': 'true'}
    lookahead = config('agent', 'cal_lookahead') * 24 * 60 * 60
    if lookahead:
        params['cutoff'] = str((timestamp() + lookahead) * 1000)
    uri = f'{endpoint}/calendar?{urlencode(params)}'
    try:
        calendar = http_request(uri)
        UpstreamState.update_sync_time(config('server', 'url'))
    except pycurl.error as e:
        logger.error('Could not get schedule: %s', e)
        return

    try:
        events = parse_calendar(json.loads(calendar.decode('utf-8')),
                                agent_id)
    except Exception:
        logger.exception('Could not parse calendar')
        return
    db.query(UpcomingEvent).delete()
    for event in events:
        # Ignore events that have already ended
        if event['dtend'] <= timestamp() or not records_locally(event):
            continue
        e = UpcomingEvent()
        e.start = event['dtstart']
        e.end = event['dtend']
        e.uid = event['uid']
        e.title = event['summary']
        e.set_data(event)
        db.add(e)
    db.commit()


def control_loop():
    '''Main loop, retrieving the schedule.
    '''
    set_service_status_immediate(Service.SCHEDULE, ServiceStatus.BUSY)
    notify.notify('READY=1')
    while not terminate():
        notify.notify('WATCHDOG=1')
        # Try getting an updated schedule
        get_schedule()
        session = get_session()
        next_event = session.query(UpcomingEvent)\
                            .filter(UpcomingEvent.end > timestamp())\
                            .order_by(UpcomingEvent.start)\
                            .first()
        if next_event:
            logger.info('Next scheduled recording: %s',
                        datetime.fromtimestamp(next_event.start))
            notify.notify('STATUS=Next scheduled recording: %s' %
                          datetime.fromtimestamp(next_event.start))
        else:
            logger.info('No scheduled recording')
            notify.notify('STATUS=No scheduled recording')
        session.close()

        next_update = timestamp() + config('agent', 'update_frequency')
        while not terminate() and timestamp() < next_update:
            time.sleep(0.1)

    logger.info('Shutting down schedule service')
    set_service_status_immediate(Service.SCHEDULE, ServiceStatus.STOPPED)


def run():
    '''Start the capture agent.
    '''
    control_loop()
