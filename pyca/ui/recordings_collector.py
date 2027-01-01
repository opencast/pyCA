from prometheus_client.metrics_core import GaugeMetricFamily
from prometheus_client.registry import REGISTRY

from pyca.db import with_session, RecordedEvent, UpcomingEvent, Status
from pyca.utils import timestamp


@with_session
def count_events(session, recordings):
    '''
    Add the number of upcoming and recorded events to the given metric
    '''
    recorded_events = session.query(RecordedEvent)

    for status in Status.values():
        recordings.add_metric(
            [Status.str(status)],
            value=recorded_events.filter(RecordedEvent.status == status)
                                 .count()
        )

    recorded_events = session.query(RecordedEvent)\
                             .filter(RecordedEvent.end > timestamp())

    recorded_event_ids = [event.uid for event in recorded_events]

    upcoming_events = (session.query(UpcomingEvent)
                              .filter(UpcomingEvent.uid
                                      not in recorded_event_ids)
                              .count())

    recordings.add_metric(
        ['upcoming'],
        value=upcoming_events
    )

    return recordings


class RecordingsCollector(object):

    def __init__(self, registry=REGISTRY):
        registry.register(self)

    def describe(self):
        '''
        Return the metrics without any samples. The registry uses this when the
        collector is registered. Without it, collect() would be called, which
        needs the database before the configuration is loaded.
        '''
        yield self.metric()

    @staticmethod
    def metric():
        return GaugeMetricFamily(
            'pyca_events_count',
            'Count of Recorded Events with different status',
            labels=['type']
        )

    def collect(self):
        '''
        Return metrics about upcoming and recorded Events
        '''
        yield count_events(self.metric())


RECORDINGS_COLLECTOR = RecordingsCollector()
