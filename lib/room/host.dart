import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'ledger.dart';
import 'web.dart';

const maxVideoBytes = 128 * 1024 * 1024;
const cameraSlots = ['left', 'right'];

class RoomHost {
  RoomHost(this.db, this.command, this.recording);
  final Ledger db;
  final Future<void> Function(String) command;
  final bool Function() recording;
  HttpServer? server;
  final _random = Random.secure();
  final pins = <String, String>{};
  final _roles = <String, String>{};
  final _seen = <String, int>{};
  final _bad = <int>[];
  final _waiting = <String, Completer<Row>>{};
  final _jobs = <String, List<Row>>{};
  final _uploading = <String>{};
  final _playlist = <Row>[];
  final _pending = <String, Timer>{};
  bool _busy = false;
  int get port => server!.port;
  bool online(String role) =>
      nowMs() - (_seen[role] ?? 0) < (role == 'tv' ? 80000 : 5500);
  List<String> get cameras => cameraSlots.where(online).toList();

  String _pin() {
    String p;
    do {
      p = (10000000 + _random.nextInt(90000000)).toString();
    } while (pins.containsValue(p));
    return p;
  }

  Future<void> start({InternetAddress? address, int port = 8765}) async {
    for (final k in ['control', 'tv', ...cameraSlots]) {
      pins[k] = _pin();
    }
    server = await HttpServer.bind(address ?? InternetAddress.anyIPv4, port);
    server!.idleTimeout = const Duration(seconds: 15);
    server!.listen(_handle);
  }

  Future<void> stop() async {
    for (final timer in _pending.values) {
      timer.cancel();
    }
    _pending.clear();
    for (final c in _waiting.values) {
      if (!c.isCompleted) c.complete({});
    }
    _roles.clear();
    await server?.close(force: true);
    server = null;
  }

  Future<String> trigger() async {
    final time = nowMs();
    final slots = cameras;
    final id = await db.begin(slots, time);
    for (final slot in slots) {
      final job = {'id': id, 'time': time};
      // Keep a trigger until the camera acknowledges a local snapshot.
      (_jobs[slot] ??= []).add(job);
      final c = _waiting.remove(slot);
      if (c != null && !c.isCompleted) {
        c.complete(job);
      }
    }
    _pending[id] = Timer(
      const Duration(seconds: 12),
      () => _ready(id, force: true),
    );
    return id;
  }

  Future<void> attach(
    String id,
    String slot,
    String path,
    int start,
    int duration,
  ) async {
    await db.attach(id, slot, path, start, duration);
    _ready(id);
  }

  void _ready(String id, {bool force = false}) {
    final s = db.swings[id];
    if (!_pending.containsKey(id) || s == null) return;
    if (!force && s['views'].length != s['expected'].length) return;
    _pending.remove(id)?.cancel();
    if (s['views'].isNotEmpty && db.publicSwing(id)['duration'] >= 100) {
      play(id);
    }
  }

  void play(String id, {bool priority = false}) {
    final s = db.publicSwing(id);
    if (s['duration'] < 100) throw StateError('没有可同步的片段');
    if (_playlist.length >= 64) _playlist.removeAt(0);
    final job = {'ticket': roomId(), 'id': id};
    if (priority && _playlist.isNotEmpty) {
      _playlist.insert(1, job);
    } else {
      _playlist.add(job);
    }
  }

  Future<Row> _body(HttpRequest r) async {
    if (r.contentLength < 0 || r.contentLength > 4096) {
      throw const FormatException();
    }
    return jsonDecode(
      await utf8.decoder.bind(r).join().timeout(const Duration(seconds: 5)),
    );
  }

  Future<void> _handle(HttpRequest r) async {
    final out = r.response;
    out.headers.set('Cache-Control', 'no-store');
    out.headers.set('X-Content-Type-Options', 'nosniff');
    out.headers.set('X-Frame-Options', 'DENY');
    out.headers.set('Referrer-Policy', 'no-referrer');
    out.headers.set(
      'Content-Security-Policy',
      "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
    );
    out.headers.contentType = ContentType.json;
    try {
      final result = await _route(r);
      if (result != null) out.write(jsonEncode(result));
    } catch (e) {
      try {
        out.statusCode = e is HttpException
            ? 403
            : e is FileSystemException
            ? 404
            : 400;
        out.write(
          jsonEncode({'error': e is StateError ? e.message : '请求失败，请检查配对和机位'}),
        );
      } catch (_) {}
    } finally {
      try {
        await out.close();
      } catch (_) {}
    }
  }

  Future<Row?> _route(HttpRequest r) async {
    final path = r.uri.path;
    final out = r.response;
    final origin = r.headers.value('origin');
    if (origin != null && origin != 'http://${r.headers.value("host")}') {
      throw const HttpException('origin');
    }
    if (path == '/' && r.method == 'GET') {
      out.headers.contentType = ContentType.html;
      out.write(roomWeb);
      return null;
    }
    if (path == '/pair' && r.method == 'POST') {
      _bad.removeWhere((t) => nowMs() - t > 60000);
      if (_bad.length >= 10) {
        out.statusCode = 429;
        return {'error': '请一分钟后重试'};
      }
      final body = await _body(r);
      final role = body['role'];
      if (!pins.containsKey(role) || body['pin'] != pins[role]) {
        _bad.add(nowMs());
        throw const HttpException('pin');
      }
      _roles.removeWhere((_, v) => v == role);
      _seen.remove(role);
      _jobs.remove(role);
      final oldPoll = _waiting.remove(role);
      if (oldPoll != null && !oldPoll.isCompleted) oldPoll.complete({});
      final token = roomId() + roomId();
      _roles[token] = role;
      pins[role] = _pin();
      if (role == 'control') {
        out.cookies.add(
          Cookie('swing', token)
            ..httpOnly = true
            ..sameSite = SameSite.strict
            ..path = '/',
        );
        return {'ok': true};
      }
      return {
        'token': token,
        'now': nowMs(),
        if (cameraSlots.contains(role)) 'hostId': db.hostId,
      };
    }
    final auth = r.headers.value('authorization');
    final token = auth != null && auth.startsWith('Bearer ')
        ? auth.substring(7)
        : r.cookies.where((c) => c.name == 'swing').firstOrNull?.value;
    final role = _roles[token];
    if (role == null) throw const HttpException('pair');
    if (r.method == 'GET' && path == '/clock') return {'now': nowMs()};
    if (cameraSlots.contains(role)) {
      if (path == '/poll' && r.method == 'GET') {
        if (r.uri.queryParameters['ready'] == '1') {
          _seen[role] = nowMs();
        } else {
          _seen.remove(role);
        }
        final q = _jobs[role] ??= [];
        q.removeWhere((j) => nowMs() - j['time'] > 1500);
        q.removeWhere((job) => job['id'] == r.uri.queryParameters['ack']);
        if (q.isNotEmpty && online(role)) {
          return {...q.first, 'armed': recording()};
        }
        if (online(role) != recording()) return {'armed': recording()};
        final old = _waiting.remove(role);
        if (old != null && !old.isCompleted) old.complete({});
        final c = _waiting[role] = Completer<Row>();
        final msg = await c.future.timeout(
          const Duration(seconds: 2),
          onTimeout: () => {},
        );
        if (_waiting[role] == c) _waiting.remove(role);
        if (_roles[token] != role) throw const HttpException('expired');
        return {...msg, 'armed': recording()};
      }
      if (path.startsWith('/upload/') && r.method == 'PUT') {
        final id = r.uri.pathSegments.last;
        final s = db.swings[id];
        if (s == null ||
            !s['expected'].contains(role) ||
            r.contentLength < 12 ||
            r.contentLength > maxVideoBytes) {
          throw const HttpException('upload');
        }
        final key = '${id}_$role';
        if (!_uploading.add(key)) throw StateError('上传中');
        final tmp = File('${db.root.path}/$key.part');
        try {
          if (s['views'][role] != null) {
            await r.drain<void>();
            return {'ok': true};
          }
          final start = int.parse(r.headers.value('x-start')!);
          final duration = int.parse(r.headers.value('x-duration')!);
          await r
              .cast<List<int>>()
              .timeout(const Duration(seconds: 15))
              .pipe(tmp.openWrite());
          final head = await tmp.openRead(0, 12).first;
          if (await tmp.length() != r.contentLength ||
              ascii.decode(head.sublist(4, 8)) != 'ftyp' ||
              _roles[token] != role) {
            throw const FormatException();
          }
          final file = await tmp.rename('${db.root.path}/$key.mp4');
          await attach(id, role, file.path, start, duration);
          return {'ok': true};
        } finally {
          _uploading.remove(key);
          if (await tmp.exists()) await tmp.delete();
        }
      }
      throw const HttpException('role');
    }
    _seen[role] = nowMs();
    if (path.startsWith('/media/') && ['GET', 'HEAD'].contains(r.method)) {
      final parts = r.uri.pathSegments;
      final view = db.swings[parts[1]]?['views']?[parts[2]];
      if (view == null) throw const HttpException('media');
      await _media(r, File(view['path']));
      return null;
    }
    if (role == 'tv') {
      if (path == '/next' && r.method == 'GET') {
        if (_playlist.isEmpty) return {};
        final job = _playlist.first;
        return {...db.publicSwing(job['id']), 'ticket': job['ticket']};
      }
      if (path == '/ack' && r.method == 'POST') {
        final body = await _body(r);
        if (_playlist.isNotEmpty &&
            _playlist.first['ticket'] == body['ticket']) {
          _playlist.removeAt(0);
        }
        return {'ok': true};
      }
      throw const HttpException('role');
    }
    if (path == '/state' && r.method == 'GET') {
      return {
        ...db.browse(),
        'armed': recording(),
        'cameras': cameras,
        'tv': online('tv'),
      };
    }
    if (path != '/command' ||
        r.method != 'POST' ||
        r.headers.value('x-swing') != '1') {
      throw const HttpException('command');
    }
    final body = await _body(r);
    final String action = body['action'];
    final String id = body['id'] ?? '';
    if (['start', 'stop', 'capture'].contains(action)) {
      if (_busy) throw StateError('请等待当前操作完成');
      _busy = true;
      try {
        await command(action);
        if (action != 'capture') {
          for (final c in _waiting.values) {
            if (!c.isCompleted) c.complete({});
          }
          _waiting.clear();
        }
      } finally {
        _busy = false;
      }
    } else if (action == 'play') {
      play(id, priority: true);
    } else {
      await db.edit(action, id, value: body['value'] ?? '');
    }
    return {'ok': true};
  }

  Future<void> _media(HttpRequest r, File file) async {
    final out = r.response;
    final length = await file.length();
    var start = 0, end = length - 1;
    final range = r.headers.value('range');
    if (range != null) {
      final m = RegExp(r'^bytes=(\d*)-(\d*)$').firstMatch(range);
      if (m == null || range == 'bytes=-') {
        out.statusCode = 416;
        return;
      }
      if (m[1]!.isEmpty) {
        start = max(0, length - int.parse(m[2]!));
      } else {
        start = int.parse(m[1]!);
        end = min(end, int.tryParse(m[2]!) ?? end);
      }
      if (start > end) {
        out.statusCode = 416;
        out.headers.set('Content-Range', 'bytes */$length');
        return;
      }
      out.statusCode = 206;
      out.headers.set('Content-Range', 'bytes $start-$end/$length');
    }
    out.headers.set('Accept-Ranges', 'bytes');
    out.headers.contentType = ContentType('video', 'mp4');
    out.contentLength = end - start + 1;
    if (r.method != 'HEAD') await out.addStream(file.openRead(start, end + 1));
  }
}
