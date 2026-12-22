import 'dart:convert';
import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:swingcapture/room/ledger.dart';
import 'package:swingcapture/room/host.dart';
import 'package:swingcapture/room/peer.dart';

void main() {
  late Directory dir;
  late Ledger db;
  setUp(() async {
    dir = await Directory.systemTemp.createTemp('swingtest');
    db = Ledger(dir);
    await db.open();
  });
  tearDown(() async {
    await dir.delete(recursive: true);
  });
  test(
    'independent visits survive restart, append 6–8, preserve all IDs and angles',
    () async {
      final old = await db.enter();
      await db.edit('name', old, value: 'A');
      final ids = <String>[];
      Future<void> add() async {
        final id = await db.begin(['left', 'right'], 5000);
        ids.add(id);
        await Future.wait([
          for (final slot in ['front', 'left', 'right'])
            db.attach(id, slot, '/$id/$slot', 1000, 4000),
        ]);
      }

      for (int i = 0; i < 5; i++) {
        await add();
      }
      final fresh = await db.enter();
      await db.suggest(fresh, old);
      for (int i = 0; i < 3; i++) {
        await add();
      }
      db = Ledger(dir);
      await db.open();
      expect(db.groups[fresh]['suggestion'], old);
      expect(db.swings[ids.last]['number'], 3);
      await db.edit('dismiss', fresh);
      await db.suggest(fresh, old);
      expect(db.groups[fresh]['suggestion'], isNull);
      await expectLater(db.edit('merge', old, value: fresh), throwsStateError);
      await db.edit('merge', fresh, value: old);
      await expectLater(db.edit('merge', fresh, value: old), throwsStateError);
      db = Ledger(dir);
      await db.open();
      expect(db.active, old);
      for (int i = 0; i < 8; i++) {
        final s = db.swings[ids[i]];
        expect(s['number'], i + 1);
        expect(s['group'], old);
        expect(s['views'].length, 3);
        expect(s['views']['right']['path'], '/${ids[i]}/right');
      }
      final another = await db.enter();
      await db.edit('move', ids.last, value: another);
      expect(db.swings[ids.last]['number'], 1);
      expect(db.swings[ids.last]['views'].length, 3);
      expect(db.swings[ids.first]['number'], 1);
    },
  );
  test(
    'real sockets, scoped pairing, two camera uploads, seek ranges and replay acknowledgement',
    () async {
      bool armed = true;
      final commands = <String>[];
      final server = RoomHost(db, (cmd) async {
        commands.add(cmd);
        armed = cmd != 'stop';
      }, () => armed);
      await server.start(address: InternetAddress.loopbackIPv4, port: 0);
      final base = Uri.parse('http://127.0.0.1:${server.port}');
      final client = HttpClient();
      final peers = <RoomPeer>[];
      addTearDown(() async {
        for (final p in peers) {
          p.close();
        }
        client.close(force: true);
        await server.stop();
      });
      String cookie = '';
      Future<(int, String)> request(
        String path, {
        String? role,
        String? bearer,
        Row? body,
        String? range,
      }) async {
        final req = await client.openUrl(
          body == null ? 'GET' : 'POST',
          base.resolve(path),
        );
        if (bearer != null) req.headers.set('Authorization', 'Bearer $bearer');
        if (role == 'web') req.headers.set('Cookie', cookie);
        if (range != null) req.headers.set('Range', range);
        if (body != null) {
          final bytes = utf8.encode(jsonEncode(body));
          req.contentLength = bytes.length;
          req.headers.set('x-swing', '1');
          req.add(bytes);
        }
        final res = await req.close();
        if (res.cookies.isNotEmpty) cookie = 'swing=${res.cookies.first.value}';
        return (res.statusCode, await utf8.decoder.bind(res).join());
      }

      expect((await request('/state')).$1, 403);
      final pin = server.pins['control'];
      expect(
        (await request('/pair', body: {'role': 'control', 'pin': pin})).$1,
        200,
      );
      expect(
        (await request('/pair', body: {'role': 'control', 'pin': pin})).$1,
        403,
      );
      final tv = jsonDecode(
        (await request(
          '/pair',
          body: {'role': 'tv', 'pin': server.pins['tv']},
        )).$2,
      )['token'];
      expect(
        (await request('/command', bearer: tv, body: {'action': 'stop'})).$1,
        403,
      );
      expect(
        (await request('/command', role: 'web', body: {'action': 'start'})).$1,
        200,
      );
      expect(commands, ['start']);
      for (final side in cameraSlots) {
        final peer = RoomPeer(base, side, (b) async => b, (id) async {
          final file = File('${dir.path}/$id-$side.new');
          await file.writeAsString('0000ftyp0000$side');
          return {
            'path': file.path,
            'duration': 4000,
            'start':
                db.swings[id]['time'] - 4000 + (side == 'right' ? 150 : 50),
          };
        }, (_) {});
        peers.add(peer);
        await peer.connect(server.pins[side]!);
      }
      Future<void> waitFor(bool Function() check) async {
        for (int i = 0; i < 150 && !check(); i++) {
          await Future<void>.delayed(const Duration(milliseconds: 50));
        }
        expect(check(), true);
      }

      await waitFor(() => server.cameras.length == 2);
      final id = await server.trigger();
      final file = await File(
        '${dir.path}/front.mp4',
      ).writeAsString('0000ftyp0000front');
      await server.attach(
        id,
        'front',
        file.path,
        db.swings[id]['time'] - 4000,
        4000,
      );
      await waitFor(() => db.swings[id]['views'].length == 3);
      final job = jsonDecode((await request('/next', bearer: tv)).$2);
      expect(job['id'], id);
      expect(job['views'].map((v) => v['slot']), ['left', 'front', 'right']);
      expect(job['views'][1]['offset'], closeTo(150, 20));
      expect(job['duration'], closeTo(3850, 20));
      expect((await request('/media/$id/left')).$1, 403);
      expect(
        await request('/media/$id/left', role: 'web', range: 'bytes=12-'),
        (206, 'left'),
      );
      expect(
        (await request('/media/$id/right', bearer: tv, range: 'bytes=999-')).$1,
        416,
      );
      expect(
        (await request('/state', role: 'web')).$2,
        isNot(contains(dir.path)),
      );
      await request('/ack', bearer: tv, body: {'ticket': job['ticket']});
      expect((await request('/next', bearer: tv)).$2, '{}');
      await request(
        '/command',
        role: 'web',
        body: {'action': 'play', 'id': id},
      );
      expect(jsonDecode((await request('/next', bearer: tv)).$2)['id'], id);
      await request('/command', role: 'web', body: {'action': 'stop'});
      await waitFor(() => server.cameras.isEmpty);
    },
  );
  test(
    'a re-paired camera retries only its own saved uploads after restart',
    () async {
      final id = await db.begin(['left'], nowMs());
      final hostId = db.hostId;
      db = Ledger(dir);
      await db.open();
      expect(db.hostId, hostId);
      final waiting = await Directory('${dir.path}/side').create();
      final clip = await File(
        '${waiting.path}/${id}_pending.mp4',
      ).writeAsString('0000ftyp0000delayed');
      final metadata = jsonEncode({
        'path': clip.path,
        'start': db.swings[id]['time'] - 4000,
        'duration': 4000,
      });
      final job = await File(
        '${waiting.path}/${hostId}_left_$id.job',
      ).writeAsString(metadata);
      final other = await File(
        '${waiting.path}/${roomId()}_left_$id.job',
      ).writeAsString(metadata);
      final server = RoomHost(db, (_) async {}, () => false);
      await server.start(address: InternetAddress.loopbackIPv4, port: 0);
      final peer = RoomPeer(
        Uri.parse('http://127.0.0.1:${server.port}'),
        'left',
        (on) async => on,
        (_) async => throw StateError('no recapture'),
        (_) {},
      )..outbox = waiting;
      addTearDown(() async {
        peer.close();
        await server.stop();
      });
      await peer.connect(server.pins['left']!);
      for (int i = 0; i < 100 && await job.exists(); i++) {
        await Future<void>.delayed(const Duration(milliseconds: 50));
      }
      expect(await job.exists(), false);
      expect(await other.exists(), true);
      expect(
        await File(db.swings[id]['views']['left']['path']).readAsString(),
        '0000ftyp0000delayed',
      );
    },
  );
}
