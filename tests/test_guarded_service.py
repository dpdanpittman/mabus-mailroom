"""Loopback service policy and Google writes, without a listener or a Google account."""
import json
import sys

import httpx
import pytest
from mcp import Client
from conftest import unwrap
from fakes import FakeGmail, config_with
from test_calendar import DictStore, Pipe, TTY

from mabus_mailroom import cli, gateway, server
from mabus_mailroom.calendar import CalendarClient, CalendarError
from mabus_mailroom.config import (Config, MODE_READONLY, MODE_SEND, SCOPE_CALENDAR_EVENTS,
                                   SCOPE_CALENDAR_READONLY, SCOPE_COMPOSE, SCOPE_DRIVE_FILE)
from mabus_mailroom.drive import DriveClient, DriveError
from mabus_mailroom.service import MultiGmail, ToolError, DRIVE_CONTENT_BYTES


async def token(force): return 'synthetic'


def config():
    cfg = config_with(home=MODE_SEND, other=MODE_READONLY)
    cfg.accounts['home'].scopes += [SCOPE_CALENDAR_EVENTS,SCOPE_CALENDAR_READONLY,SCOPE_DRIVE_FILE]
    return cfg


def service(http, read_only=False):
    return MultiGmail(config(), {'home':FakeGmail(),'other':FakeGmail()}, read_only=read_only,
                      calendars={'home':CalendarClient(http,token)},drives={'home':DriveClient(http,token)})


@pytest.mark.parametrize('flags,msg',[
    (['--http','127.0.0.1:15161','--no-confirm-send'],'--http serves read-only; --no-confirm-send does not apply'),
    (['--http-writes'],'needs --http'),
    (['--http','127.0.0.1:15161','--http-writes'],'only with --no-confirm-send'),
    (['--http','127.0.0.1:15161','--http-writes','--no-confirm-send','--read-only'],'contradict each other'),
])
def test_http_refused_before_binding(flags,msg,capsys):
    assert cli.main(['serve',*flags])==1
    assert msg in capsys.readouterr().err


@pytest.mark.parametrize('flags,write', [([], False),
                                         (['--http-writes', '--no-confirm-send',
                                           '--google-auth-socket', '/nonexistent-door.sock',
                                           '--http-peer-user', '4242'], True)])
def test_http_lists_real_tools_without_binding(monkeypatch,flags,write):
    cfg=config(); store=DictStore()
    monkeypatch.setattr(Config,'load',classmethod(lambda cls:cfg))
    monkeypatch.setattr(cli,'_open_store',lambda _:store)
    store.data['client']={'client_id':'fixture','client_secret':'fixture'}
    for a in cfg.accounts.values(): store.data['account:'+a.alias]={'refresh_token':'fixture','scopes':a.scopes}
    names=set()
    async def capture(s,**_kw):
        async with Client(s) as client:
            names.update(t.name for t in (await client.list_tools()).tools)
    monkeypatch.setattr(server.MCPServer,'run_streamable_http_async',capture)
    async def capture_guarded(s,host,port,uid):
        assert uid==4242
        await capture(s)
    monkeypatch.setattr(gateway,'run_guarded_http',capture_guarded)
    assert cli.main(['serve','--http','127.0.0.1:15161',*flags])==0
    writes={'create_draft','send_message','send_draft','create_event','update_event','delete_event','respond_to_event',
            'drive_create_file','drive_update_file','drive_trash_file','drive_copy_file','drive_share_file'}
    assert names & writes == (writes if write else set())
    assert {'list_events','drive_search','drive_get_file','drive_read_file'} <= names


async def test_calendar_writes_and_individual_instance_refusal():
    seen=[]; instance=False
    def google(r):
        seen.append(r)
        return httpx.Response(200,json={'id':'xyz','attendees':[{'email':'self@example.org','self':True}],
                                        **({'recurringEventId':'series'} if instance else {})})
    async with httpx.AsyncClient(transport=httpx.MockTransport(google)) as http:
        s=service(http)
        async with Client(server.build_server(s)) as client:
            out=await client.call_tool('create_event',{'account':'home','summary':'Title','start':'2026-12-01',
                 'end':'2026-12-02','sendUpdates':'all','attendees':['other@example.org']})
            assert not out.is_error
            assert seen[-1].url.params['sendUpdates']=='all' and json.loads(seen[-1].content)['start']=={'date':'2026-12-01'}
        assert unwrap(await s.update_event('home','xyz',summary='changed'))[1]['updated']
        assert seen[-1].method=='PATCH' and json.loads(seen[-1].content)=={'summary':'changed'}
        await s.respond_to_event('home','xyz','declined')
        assert json.loads(seen[-1].content)=={'attendeesOmitted':True,'attendees':[{'email':'self@example.org','responseStatus':'declined'}]}
        await s.delete_event('home','xyz'); assert seen[-1].method=='DELETE' and seen[-1].url.params['sendUpdates']=='none'
        instance=True
        with pytest.raises(ToolError,match='whole series'): await s.delete_event('home','xyz')
        assert seen[-1].method=='GET'
        n=len(seen)
        with pytest.raises(ToolError): await s.delete_event('other','xyz')
        assert len(seen)==n


async def test_drive_tools_return_untrusted_results_and_use_narrow_endpoints():
    seen=[]; meta={'id':'F','mimeType':'text/plain','name':'fixture'}
    def google(r):
        seen.append(r)
        if r.url.params.get('alt')=='media' or r.url.path.endswith('/export'): return httpx.Response(200,content=b'fixture text')
        if 'pageSize' in r.url.params: return httpx.Response(200,json={'files':[meta]})
        if r.url.path.endswith('/permissions'): return httpx.Response(200,json={'role':'reader','type':'user'})
        return httpx.Response(200,json=meta)
    async with httpx.AsyncClient(transport=httpx.MockTransport(google)) as http:
        s=service(http)
        assert unwrap(await s.drive_search('home','trashed=false'))[1]['returned']==1
        assert unwrap(await s.drive_get_file('home','F'))[1]['file']['id']=='F'
        assert unwrap(await s.drive_read_file('home','F'))[1]['text']=='fixture text'
        meta['mimeType']='application/vnd.google-apps.document'
        assert unwrap(await s.drive_read_file('home','F'))[1]['text']=='fixture text' and seen[-1].url.path.endswith('/export')
        assert unwrap(await s.drive_create_file('home','fixture','abc'))[1]['created']
        assert seen[-1].url.path=='/upload/drive/v3/files' and b'abc' in seen[-1].content
        assert unwrap(await s.drive_update_file('home','F',name='new'))[1]['updated']
        assert seen[-1].method=='PATCH' and json.loads(seen[-1].content)=={'name':'new'}
        assert unwrap(await s.drive_copy_file('home','F'))[1]['copied'] and seen[-1].url.path.endswith('/copy')
        assert unwrap(await s.drive_trash_file('home','F'))[1]['trashed'] and json.loads(seen[-1].content)=={'trashed':True}
        assert unwrap(await s.drive_share_file('home','F','reader',email='a@example.org'))[1]['permission']['role']=='reader'
        assert json.loads(seen[-1].content)=={'role':'reader','type':'user','emailAddress':'a@example.org'}
        n=len(seen)
        with pytest.raises(ToolError): await s.drive_copy_file('other','F')
        with pytest.raises(ToolError): await s.drive_create_file('home','big','é'*(DRIVE_CONTENT_BYTES//2+1))
        s.read_only=True
        with pytest.raises(ToolError): await s.drive_trash_file('home','F')
        assert len(seen)==n


async def test_read_byte_limit_and_no_write_retry():
    calls=[]
    def google(r):
        calls.append(r.method)
        return httpx.Response(200,content=b'x'*(DRIVE_CONTENT_BYTES+1)) if r.method=='GET' else httpx.Response(401)
    async with httpx.AsyncClient(transport=httpx.MockTransport(google)) as http:
        drive=DriveClient(http,token)
        with pytest.raises(DriveError,match='cap'): await drive.read_media('F',DRIVE_CONTENT_BYTES)
        with pytest.raises(DriveError): await drive.trash_file('F')
        with pytest.raises(CalendarError): await CalendarClient(http,token).create_event('primary',{})
        assert calls==['GET','PATCH','POST']


def test_write_export_checks_both_grants_and_fd(monkeypatch,tmp_path,capsys):
    cfg=config(); store=DictStore(); home=cfg.accounts['home']
    home.scopes=[SCOPE_COMPOSE]; store.data['account:home']={'refresh_token':'fixture','scopes':[SCOPE_COMPOSE]}
    monkeypatch.setattr(Config,'load',classmethod(lambda cls:cfg)); monkeypatch.setattr(cli,'_open_store',lambda _:store)
    with monkeypatch.context() as patch:
        pipe=Pipe(); patch.setattr(sys,'stdout',pipe.w)
        assert cli.main(['export-credential','home'])==1
        assert capsys.readouterr().err=="mabus-mailroom: account 'home' holds the gmail.compose (draft and send) grant; a service copy is read-only, so re-add it read-only (`mabus-mailroom add home` without --drafts or --send) first\n"
        home.scopes=[]
        assert cli.main(['export-credential','home'])==1
        assert capsys.readouterr().err=="mabus-mailroom: the stored token of 'home' carries the gmail.compose (draft and send) grant; a service copy is read-only, so re-add the account read-only first\n"
        store.data['account:home']['scopes']=[SCOPE_CALENDAR_EVENTS,SCOPE_DRIVE_FILE,SCOPE_COMPOSE]
        assert cli.main(['export-credential','home','--write-service'])==0
        assert json.loads(pipe.value())==store.data['account:home']
    with (tmp_path/'redirect').open('w') as file, monkeypatch.context() as patch:
        patch.setattr(sys,'stdout',file); assert cli.main(['export-credential','home','--write-service'])==1
    assert (tmp_path/'redirect').read_bytes()==b''
    monkeypatch.setattr(sys,'stdout',TTY()); assert cli.main(['export-credential','home','--write-service'])==1
