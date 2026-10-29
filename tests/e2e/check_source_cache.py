"""Real Parsing gRPC against an HTTP API fixture and an isolated temporary database.

Only the fixture worker's Travelpayouts URL is redirected. Production HTTP parsing,
retries, PostgreSQL snapshots and gRPC run unchanged; no live credentials are used.
The existing Compose services and their application database are left running.
"""
import argparse
import asyncio
import json
import os
import re
import subprocess
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = '/repo/tests/e2e/check_source_cache.py'
DUMMY_TOKEN = 'odin-e2e-public-fixture-token'
PARAMS = {'origin_id': 'MOW', 'destination_id': 'HRG', 'date_out': '2050-11-10',
          'nights': 7, 'adults': 2}


def fixture():
    """A local, deterministic fixture of the documented prices_for_dates API."""
    class Handler(BaseHTTPRequestHandler):
        calls = 0

        def do_GET(self):
            query = parse_qs(urlsplit(self.path).query)
            if urlsplit(self.path).path == '/__stats':
                result = {'calls': type(self).calls}
            else:
                assert self.headers.get('X-Access-Token') == DUMMY_TOKEN
                origin, destination, day = (query[key][0] for key in ('origin', 'destination', 'departure_at'))
                assert (origin, destination) in {('MOW', 'HRG'), ('HRG', 'MOW')}
                type(self).calls += 1
                result = {'success': True, 'data': [{'origin': origin, 'destination': destination,
                    'departure_at': day+'T10:20:00+00:00', 'price': 12345, 'airline': 'ZZ',
                    'flight_number': '4242', 'duration': 280, 'transfers': 0,
                    'link': f'/search/{origin}1011{destination}1?t=fixture-4242'}]}
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    ThreadingHTTPServer(('0.0.0.0', 8090), Handler).serve_forever()


def parsing_worker():
    from common.grpc import serve
    from common.generated import parsing_pb2_grpc as rpc
    from travel_mcp import flights, grpc_server, offer_store

    # The isolated database is owned by Parsing and already migrated by goose
    # (check_source_cache); production's existing schema is never touched.
    store = offer_store.connect(shared=True)
    endpoint = os.environ['SOURCE_CACHE_FIXTURE_URL']
    assert urlsplit(endpoint).scheme == 'http' and urlsplit(endpoint).hostname.startswith('odin-source-')
    flights.API = endpoint
    asyncio.run(serve(rpc.add_ParsingServicer_to_server, grpc_server.Service(), 50052,
        readiness=lambda: grpc_server.readiness(store)))


def query():
    import grpc
    from common.generated import parsing_pb2 as pb, parsing_pb2_grpc as rpc
    with grpc.insecure_channel('127.0.0.1:50052') as channel:
        result = rpc.ParsingStub(channel).SearchTransport(pb.Query(params_json=json.dumps(PARAMS),
            schema_version='1'), timeout=30,
            metadata=(('session-id', 'source-cache-fixture'), ('trace-id', uuid.uuid4().hex)))
    assert result.schema_version == '1'
    print(json.dumps({'data': json.loads(result.data_json), 'fetched_at': result.fetched_at,
        'sources_used': [{'source': row.source, 'live': row.live, 'stale': row.stale,
                         'fetched_at': row.fetched_at} for row in result.sources_used]}), flush=True)


def check_source_cache(project):
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,62}', project):
        raise ValueError('Invalid Compose project name')
    unique = uuid.uuid4().hex[:16]
    database = 'odin_e2e_source_'+unique
    fixture_name, worker_name = 'odin-source-http-'+unique, 'odin-source-parsing-'+unique
    assert re.fullmatch(r'odin_e2e_source_[a-f0-9]{16}', database)
    compose = ['compose', '--env-file', '.env.example', '-p', project]

    def docker(*args, required=True):
        # Do not include command arguments or inspect output in errors: they can
        # contain the existing Parsing database password.
        try:
            result = subprocess.run(['docker', *args], cwd=ROOT, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
        except subprocess.TimeoutExpired:
            raise TimeoutError('Docker '+args[0]+' timed out') from None
        if required and result.returncode:
            detail = re.sub(r"postgres[^\s'\"]*://[^\s'\"]+", '[database-url]', result.stderr.strip())[:300]
            raise RuntimeError('Docker '+args[0]+' failed with exit '+str(result.returncode)+': '+detail)
        return result.stdout.strip()

    ids = docker(*compose, 'ps', '-q', 'parsing').splitlines()
    if len(ids) != 1:
        raise RuntimeError('Source-cache acceptance requires one running Parsing replica')
    info = json.loads(docker('inspect', ids[0]))[0]
    environment = dict(entry.split('=', 1) for entry in info['Config']['Env'] if '=' in entry)
    current = urlsplit(environment.get('PARSING_DATABASE_URL') or environment['DATABASE_URL'])
    if current.hostname != 'postgres' or current.username != 'parsing':
        raise ValueError('Unexpected Parsing database connection')
    isolated_url = urlunsplit(current._replace(path='/'+database))
    # Docker's containerd backend can report an unaddressable config digest in
    # Container.Image; the Compose image reference remains locally runnable.
    image = info['Config']['Image']
    network = project+'_default'
    mount = str(ROOT)+':/repo:ro'
    created_database = False

    def sql(statement):
        return docker(*compose, 'exec', '-T', 'postgres', 'psql', '-U', 'odin', '-d', database,
            '-v', 'ON_ERROR_STOP=1', '-At', '-c', statement)

    def ready(container, command):
        deadline = time.monotonic()+60
        while time.monotonic() < deadline:
            if docker('exec', container, *command, required=False) == 'ready':
                return
            time.sleep(.25)
        raise TimeoutError('Source-cache fixture did not become ready')

    def search():
        return json.loads(docker('exec', worker_name, 'python', SCRIPT, '--mode', 'query'))

    def offers(result):
        output = {}
        for direction in ('outbound', 'return'):
            rows = result['data'][direction]
            assert len(rows) == 1, (direction, 'fixture flight missing or synthetic fallback returned')
            row = rows[0]
            assert row['kind'] == 'flight' and row['source'] == 'aviasales'
            assert row['carrier'] == 'ZZ' and row['price_rub'] == 24690
            assert row['id'].endswith('ZZ4242') and 'fixture-4242' in row['booking_url']
            output[direction] = {key: row[key] for key in ('id', 'source', 'carrier', 'price_rub',
                'depart_at', 'arrive_at', 'booking_url')}
        return output

    try:
        created_database = True
        docker(*compose, 'exec', '-T', 'postgres', 'psql', '-U', 'odin', '-d', 'postgres',
            '-v', 'ON_ERROR_STOP=1', '-c', f'CREATE DATABASE "{database}" OWNER parsing')
        sql('CREATE SCHEMA parsing AUTHORIZATION parsing')
        # The same goose migrations as the Compose migrate service, for the parsing schema only.
        goose_url = urlunsplit(('postgres', current.netloc, '/'+database, 'sslmode=disable', ''))
        docker(*compose, 'run', '--rm', '--no-deps', '-T', '--entrypoint', 'goose', 'migrate',
            '-dir', '/migrations/parsing', '-table', 'parsing.goose_db_version', 'postgres', goose_url, 'up')
        docker('run', '--pull=never', '-d', '--name', fixture_name, '--network', network, '-v', mount,
            image, 'python', SCRIPT, '--mode', 'http-fixture')
        ready(fixture_name, ['python', '-c',
            "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/__stats'); print('ready')"])
        docker('run', '--pull=never', '-d', '--name', worker_name, '--network', network, '-v', mount,
            '-e', 'DATABASE_URL='+isolated_url, '-e', 'PARSING_DATABASE_URL='+isolated_url,
            '-e', 'TRAVELPAYOUTS_LIVE=on', '-e', 'FLIGHTS_SOURCE=aviasales',
            '-e', 'AVIASALES_TOKEN='+DUMMY_TOKEN,
            '-e', 'SOURCE_CACHE_FIXTURE_URL=http://'+fixture_name+':8090/prices_for_dates',
            image, 'python', SCRIPT, '--mode', 'parsing-worker')
        # The installed probe prints no output on success, so wrap its exit code.
        probe = ['sh', '-c', 'grpc_health_probe -addr=localhost:50052 >/dev/null 2>&1 && echo ready']
        ready(worker_name, probe)
        first = search()
        expected = offers(first)
        provenance = [row for row in first['sources_used'] if row['source'] == 'travelpayouts']
        assert provenance and all(row['live'] and not row['stale'] and row['fetched_at'] for row in provenance)
        stats = json.loads(docker('exec', fixture_name, 'python', '-c',
            "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8090/__stats').read().decode())"))
        assert stats['calls'] == 2, stats
        assert sql("SELECT count(*) FROM parsing.source_fetch WHERE source='travelpayouts' "
                   "AND kind='flight' AND request_key LIKE '%:day:%' "
                   "AND status='ok' AND http_code=200 AND attempts=1") == '2'

        # Expire only this disposable database's snapshots. Then the real retry
        # path must encounter the stopped HTTP fixture before using stale data.
        sql("UPDATE parsing.source_fetch SET fetched_at=now()-interval '7 hours'; "
            "UPDATE parsing.offer SET valid_until=now()-interval '1 hour', "
            "payload=payload || jsonb_build_object('fetched_at',(now()-interval '7 hours')::text)")
        docker('stop', '-t', '1', fixture_name)
        assert docker('inspect', '--format', '{{.State.Running}}', fixture_name) == 'false'
        # Restart only the disposable worker: the returned offers must survive
        # in PostgreSQL, rather than in a Python process cache.
        docker('restart', worker_name)
        ready(worker_name, probe)
        second = search()
        assert offers(second) == expected, 'Source outage changed the saved fixture offer'
        provenance = [row for row in second['sources_used'] if row['source'] == 'travelpayouts']
        assert provenance and all(row['live'] and row['stale'] and row['fetched_at'] for row in provenance)
        assert second['fetched_at'] < first['fetched_at'], 'Stale provenance was replaced with a fresh timestamp'
        failures = int(sql("SELECT count(*) FROM parsing.source_fetch WHERE source='travelpayouts' "
                           "AND kind='flight' AND status='error' AND attempts=3"))
        assert failures >= 2, 'Stopped source was not actually attempted for both directions'
        report = {'http_fixture_calls': stats['calls'], 'failed_refreshes': failures,
                  'postgres_cache_survived_restart': True, 'stale_provenance': True}
    finally:
        # Both removals and DROP run even if startup/search/assertions fail.
        cleanup_errors = []
        for container in (worker_name, fixture_name):
            try:
                docker('rm', '-f', container, required=False)
                if json.loads(docker('inspect', container, required=False) or '[]'):
                    raise RuntimeError('Temporary container was not removed')
            except Exception as error:
                cleanup_errors.append(type(error).__name__)
        if created_database:
            try:
                docker(*compose, 'exec', '-T', 'postgres', 'psql', '-U', 'odin', '-d', 'postgres',
                    '-v', 'ON_ERROR_STOP=1', '-c', f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
            except Exception as error:
                cleanup_errors.append(type(error).__name__)
        if cleanup_errors:
            raise RuntimeError('Source-cache fixture cleanup failed: '+','.join(cleanup_errors))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', default='odin-e2e')
    parser.add_argument('--mode', choices=['check', 'http-fixture', 'parsing-worker', 'query'], default='check')
    args = parser.parse_args()
    if args.mode == 'http-fixture':
        fixture()
    elif args.mode == 'parsing-worker':
        parsing_worker()
    elif args.mode == 'query':
        query()
    else:
        print(json.dumps(check_source_cache(args.project)), flush=True)
