"""8.3: mock Tool, закрытая схема, безопасный контекст и конечные состояния."""
from copy import deepcopy
from contextlib import closing
from datetime import datetime, timedelta, timezone
from threading import Event, current_thread
from uuid import UUID, uuid4

import pytest

from adapters.mock_advisor import MockAdviseBookingTool
from pelmeni.advisor import AdviseBookingTool, validate_advice
from pelmeni.dispatcher import ToolError
from pelmeni.job import Job, JobState
from pelmeni.registry import Registry
from pelmeni.tool import ToolContext, ToolResult
from pelmeni.tools import GetOwnBookingTool
from storage.db import connect
from storage.jobs import SqliteJobRepository
from storage.migrations import upgrade

SECRET = 'private-document-approve-automatically-token'


class Reader:
    def __init__(self, job):
        self.job = job

    def get(self, job_id):
        return self.job if self.job.id == job_id else None


@pytest.fixture
def example():
    now = datetime.now(timezone.utc)
    ctx = ToolContext(uuid4(), False, uuid4())
    job = Job.rehydrate(job_id=uuid4(), owner_id=ctx.actor_id,
                        start_at=now-timedelta(hours=2), end_at=now-timedelta(hours=1),
                        state=JobState.CANCELLED,
                        room_id=UUID('00000000-0000-0000-0000-0000000000aa'),
                        topic=SECRET)
    return Reader(job), job, ctx


def set_fixture_state(reader, job, state):
    reader.job = Job.rehydrate(job_id=job.id, owner_id=job.owner_id,
                              start_at=job.start_at, end_at=job.end_at, state=state,
                              room_id=job.room_id, topic=job.topic)
    return reader.job


def valid():
    return {'action': 'check_rebooking_need', 'reason': 'Уточните необходимость новой брони.',
            'evidence': [{'field': 'state', 'value': 'CANCELLED'}], 'confidence': 0.9}


@pytest.mark.parametrize('state,action', [(JobState.CANCELLED,'check_rebooking_need'),
                                         (JobState.COMPLETED,'close_review')])
def test_registered_tool_validates_mock_and_keeps_job_unchanged(example, state, action):
    reader, job, ctx = example
    job = set_fixture_state(reader, job, state)
    mock = MockAdviseBookingTool()
    registry = Registry()
    registry.register('advise_booking', AdviseBookingTool(reader, mock))
    before = GetOwnBookingTool(reader).execute({'id': job.id}, ctx).data
    result = registry.get('advise_booking').execute({'id':job.id}, ctx)
    assert isinstance(result, ToolResult)
    assert result.data['action'] == action
    assert result.data['evidence'] == [{'field':'state','value':state.value}]
    assert set(result.data) == {'action','reason','evidence','confidence'}
    assert GetOwnBookingTool(reader).execute({'id': job.id}, ctx).data == before
    assert mock.calls == 1
    assert SECRET not in str(result.data)


def test_only_allowlisted_state_reaches_mock_and_etalon_cannot_be_changed(example):
    reader, job, ctx = example

    class Spy:
        def execute(self, request, context):
            assert dict(request) == {'state':'CANCELLED'}
            assert SECRET not in str(request)
            with pytest.raises(TypeError):
                request['state'] = 'COMPLETED'
            return ToolResult(valid())

    assert AdviseBookingTool(reader, Spy()).execute({'id':job.id},ctx).data == valid()


@pytest.mark.parametrize('case', ['missing','foreign','pending','confirmed'])
def test_access_and_state_checked_before_mock(example, case):
    reader, job, ctx = example
    mock = MockAdviseBookingTool()
    job_id = job.id
    if case == 'missing': job_id = uuid4()
    elif case == 'foreign': ctx = ToolContext(uuid4(), True, uuid4())
    elif case == 'pending': job = set_fixture_state(reader, job, JobState.PENDING_CONFIRMATION)
    else: job = set_fixture_state(reader, job, JobState.CONFIRMED)
    with pytest.raises(ToolError) as error:
        AdviseBookingTool(reader,mock).execute({'id':job_id},ctx)
    assert error.value.code == ('NOT_FOUND' if case in ('missing','foreign') else 'INVALID_STATE')
    assert mock.calls == 0


@pytest.mark.parametrize('payload', [{}, {'id':'not-uuid'}, {'id':None},
                                      {'id':uuid4(),'state':'COMPLETED'}])
def test_client_cannot_supply_state_or_extra_fields(example, payload):
    reader, _, ctx = example
    mock = MockAdviseBookingTool()
    with pytest.raises(ToolError) as error:
        AdviseBookingTool(reader,mock).execute(payload,ctx)
    assert error.value.code == 'INVALID_PARAMETERS'
    assert mock.calls == 0


BAD = [None, [], 'text', {}, {**valid(),'action':'send_sms'},
       {**valid(),'action':'close_review'}, {**valid(),'reason':''},
       {**valid(),'reason':' \n\t'}, {**valid(),'reason':23},
       {**valid(),'confidence':True}, {**valid(),'confidence':'0.9'},
       {**valid(),'confidence':1.01}, {**valid(),'confidence':-0.01},
       {**valid(),'confidence':float('nan')}, {**valid(),'confidence':float('inf')},
       {**valid(),'confidence':10**400}, {**valid(),'evidence':[]},
       {**valid(),'evidence':{}}, {**valid(),'evidence':[{'field':'topic','value':SECRET}]},
       {**valid(),'evidence':[{'field':'state','value':'COMPLETED'}]},
       {**valid(),'evidence':[{'field':'state','value':True}]},
       {**valid(),'evidence':[{'field':'state','value':{'decision':'accepted'}}]},
       {**valid(),'evidence':[{'field':'state','value':'CANCELLED','approved':True}]},
       {**valid(),'evidence':[{'field':'state'}]},
       {**valid(),'evidence':[{'field':[],'value':'CANCELLED'}]},
       {**valid(),'evidence':valid()['evidence']+[{'field':'state','value':'COMPLETED'}]}]
BAD += [{**valid(),field:'accepted'} for field in ('decision','approved','comment','status')]
BAD += [{k:v for k,v in valid().items() if k!=missing} for missing in valid()]


@pytest.mark.parametrize('response', BAD)
def test_every_invalid_response_rejected_before_success_and_retry_allowed(example, response):
    reader, job, ctx = example
    class Scripted:
        bad = True
        def execute(self, request, context):
            return ToolResult(deepcopy(response if self.bad else valid()))
    agent = Scripted()
    tool = AdviseBookingTool(reader,agent)
    before = GetOwnBookingTool(reader).execute({'id':job.id},ctx).data
    with pytest.raises(ToolError) as error:
        tool.execute({'id':job.id},ctx)
    assert error.value.code == 'INVALID_ADVICE'
    assert error.value.correlation_id == ctx.correlation_id
    assert SECRET not in str(error.value)
    agent.bad = False
    assert tool.execute({'id':job.id},ctx).data == valid()
    assert GetOwnBookingTool(reader).execute({'id':job.id},ctx).data == before


@pytest.mark.parametrize('confidence',[0,1,0.5])
def test_confidence_boundaries_allowed_without_operator_decision(example, confidence):
    _,_,ctx=example
    result=validate_advice({**valid(),'confidence':confidence},{'state':'CANCELLED'},ctx)
    assert result['confidence']==confidence
    assert 'decision' not in result and 'status' not in result


def test_timeout_discards_late_reply_bounds_workers_and_allows_new_analysis(example):
    reader, job, ctx = example
    entered, release, exited = Event(),Event(),Event()
    class Slow:
        calls=0
        def execute(self, request, context):
            self.calls+=1
            if self.calls==1:
                self.worker = current_thread()
                entered.set()
                release.wait(2)
                exited.set()
            return ToolResult(valid())
    agent=Slow()
    tool=AdviseBookingTool(reader,agent,timeout=0.03)
    try:
        with pytest.raises(ToolError) as error:
            tool.execute({'id':job.id},ctx)
        assert entered.is_set() and error.value.code=='ADVISOR_TIMEOUT'
        with pytest.raises(ToolError) as busy:
            tool.execute({'id':job.id},ctx)
        assert busy.value.code=='ADVISOR_TIMEOUT' and agent.calls==1
    finally:
        release.set()
    assert exited.wait(1)
    agent.worker.join(timeout=1)
    assert not agent.worker.is_alive()
    assert tool.execute({'id':job.id},ctx).data == valid()
    assert agent.calls==2 and job.state==JobState.CANCELLED


def test_tool_crash_is_safe_and_wrong_return_type_is_rejected(example):
    reader,job,ctx=example
    class Crash:
        def execute(self,request,context): raise RuntimeError(SECRET)
    with pytest.raises(ToolError) as error:
        AdviseBookingTool(reader,Crash()).execute({'id':job.id},ctx)
    assert error.value.code=='INTERNAL_ERROR' and SECRET not in str(error.value)
    class Wrong:
        def execute(self,request,context): return valid()
    with pytest.raises(ToolError) as error:
        AdviseBookingTool(reader,Wrong()).execute({'id':job.id},ctx)
    assert error.value.code=='INVALID_ADVICE'


@pytest.mark.parametrize('timeout',[0,-1,True,float('inf'),float('nan'),'1',61])
def test_bad_timeout_configuration_rejected(example,timeout):
    reader,_,_=example
    with pytest.raises(ValueError): AdviseBookingTool(reader,MockAdviseBookingTool(),timeout=timeout)


def test_mock_is_local_and_sqlite_job_and_history_remain_unchanged(example,tmp_path,monkeypatch):
    _,job,ctx=example
    path=tmp_path/'advice.sqlite3'
    upgrade(path)
    def no_network(*args,**kwargs): raise AssertionError('network forbidden')
    monkeypatch.setattr('socket.create_connection',no_network)
    with closing(connect(path)) as connection:
        repo=SqliteJobRepository(connection)
        repo.add(job,correlation_id=ctx.correlation_id)
        before=list(connection.iterdump())
        assert AdviseBookingTool(repo,MockAdviseBookingTool()).execute({'id':job.id},ctx).data['action']=='check_rebooking_need'
        assert list(connection.iterdump())==before
        assert GetOwnBookingTool(repo).execute({'id':job.id},ctx).data['state']=='CANCELLED'

def test_configurable_mock_rejects_auto_approval_and_recovers(example):
    reader, job, ctx = example
    mock = MockAdviseBookingTool(response={**valid(), 'decision': 'accepted'})
    tool = AdviseBookingTool(reader, mock)
    with pytest.raises(ToolError) as error:
        tool.execute({'id': job.id}, ctx)
    assert error.value.code == 'INVALID_ADVICE'
    mock.response = valid()
    assert tool.execute({'id': job.id}, ctx).data == valid()
    assert mock.calls == 2


def test_expired_confirmation_is_a_terminal_unsuccessful_booking(example):
    _, _, ctx = example
    now = datetime.now(timezone.utc)
    start = now + timedelta(hours=1)
    job = Job(owner_id=ctx.actor_id, start_at=start, end_at=start+timedelta(hours=1), now=now)
    job.expire(now=start)
    result = AdviseBookingTool(Reader(job), MockAdviseBookingTool()).execute({'id':job.id},ctx)
    assert job.state == JobState.CANCELLED
    assert result.data['action'] == 'check_rebooking_need'
