import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'host.dart';
import 'ledger.dart';

class RoomPeer {
  RoomPeer(this.base, this.role, this.arm, this.save, this.status);
  final Uri base;
  final String role;
  final Future<bool> Function(bool) arm;
  final Future<Row> Function(String) save;
  final void Function(String) status;
  final _client = HttpClient()..connectionTimeout = const Duration(seconds: 4);
  String _token = '';
  int _offset = 0;
  bool _closed = false;
  bool ready = false;
  bool Function()? isArmed;
  String _ack = '';
  int _lastSync = 0;
  final _pending = <String, Row>{};
  bool _sending = false;
  Directory? outbox;
  String _prefix = '';
  File _job(String id) => File('${outbox!.path}/$_prefix$id.job');

  // Keep only timing and the generated local filename. Pairing tokens are
  // never persisted, and another host or slot cannot inherit the queue.
  Future<void> _restore(String hostId) async {
    if (outbox == null) return;
    if (!RegExp(r'^[a-f0-9]{32}$').hasMatch(hostId)) {
      throw const FormatException();
    }
    _prefix = '${hostId}_${role}_';
    await for (final file in outbox!.list(followLinks: false)) {
      if (file is! File) continue;
      final name = file.uri.pathSegments.last;
      if (!name.startsWith(_prefix) || !name.endsWith('.job')) continue;
      final id = name.substring(_prefix.length, name.length - 4);
      if (!RegExp(r'^[a-f0-9]{32}$').hasMatch(id)) continue;
      try {
        final Row data = jsonDecode(await file.readAsString());
        final saved = File(data['path']);
        if (saved.parent.path == outbox!.path &&
            saved.uri.pathSegments.last.startsWith('${id}_') &&
            await saved.exists()) {
          _pending[id] = data;
        }
      } on FormatException {
        continue;
      }
    }
  }

  Future<Row> _request(String route, {Row? json, Row? upload}) async {
    final request = await _client.openUrl(
      upload != null
          ? 'PUT'
          : json == null
          ? 'GET'
          : 'POST',
      base.resolve(route),
    );
    request.followRedirects = false;
    if (_token.isNotEmpty) {
      request.headers.set('Authorization', 'Bearer $_token');
    }
    if (json != null) {
      final bytes = utf8.encode(jsonEncode(json));
      request.contentLength = bytes.length;
      request.add(bytes);
    }
    if (upload != null) {
      final file = File(upload['path']);
      request.contentLength = await file.length();
      request.headers.set('x-start', upload['start']);
      request.headers.set('x-duration', upload['duration']);
      await request
          .addStream(file.openRead())
          .timeout(
            const Duration(seconds: 40),
            onTimeout: () {
              request.abort();
              throw TimeoutException("上传超时");
            },
          );
    }
    final response = await request.close().timeout(
      Duration(seconds: upload == null ? 6 : 40),
    );
    final text = await utf8.decoder
        .bind(response)
        .join()
        .timeout(const Duration(seconds: 5));
    if (response.statusCode == 403) {
      if (upload == null) close();
      throw StateError('配对失效，请重新连接');
    }
    if (response.statusCode != 200) throw StateError('主控暂未接收');
    return jsonDecode(text);
  }

  Future<void> connect(String code) async {
    if (!cameraSlots.contains(role) ||
        base.scheme != 'http' ||
        InternetAddress.tryParse(base.host)?.type != InternetAddressType.IPv4) {
      throw StateError('请输入主控 IPv4 地址');
    }
    final reply = await _request('/pair', json: {'role': role, 'pin': code});
    _token = reply['token'];
    await _restore(reply['hostId']);
    await _sync();
    unawaited(_poll());
  }

  Future<void> _sync() async {
    var best = 100000;
    for (int i = 0; i < 4; i++) {
      final start = nowMs();
      final clock = await _request('/clock');
      final end = nowMs();
      if (end - start < best) {
        best = end - start;
        _offset = (clock['now'] as int) - ((start + end) ~/ 2);
      }
    }
    _lastSync = nowMs();
  }

  Future<void> _poll() async {
    while (!_closed) {
      try {
        if (nowMs() - _lastSync > 30000) await _sync();
        if (isArmed != null) ready = isArmed!();
        final job = await _request('/poll?ready=${ready ? 1 : 0}&ack=$_ack');
        if (_closed) return;
        if (job['id'] != null && ready) {
          final String id = job['id'];
          if (!RegExp(r'^[0-9a-f]{32}$').hasMatch(id) ||
              (nowMs() + _offset - job['time']).abs() > 1700) {
            continue;
          }
          final data = await save(id);
          data['start'] += _offset;
          _pending[id] = data;
          _ack = id;
          if (outbox != null) {
            final target = _job(id);
            final tmp = File('${target.path}.tmp');
            await tmp.writeAsString(jsonEncode(data), flush: true);
            await tmp.rename(target.path);
          }
        }
        if (job['armed'] != null && job['armed'] != ready) {
          ready = await arm(job['armed']);
          if (ready != job['armed']) throw StateError('机位未就绪');
        }
        if (_pending.isNotEmpty && !_sending) unawaited(_upload());
        status(
          _pending.isNotEmpty
              ? '等待上传 ${_pending.length} 段'
              : ready
              ? '已连接 · 正在缓冲'
              : '已连接 · 等待主控开始',
        );
      } catch (e) {
        status(_closed ? '配对失效，请断开后重新连接' : '连接或保存失败，正在重试');
        await Future<void>.delayed(const Duration(milliseconds: 850));
      }
    }
  }

  Future<void> _upload() async {
    _sending = true;
    try {
      for (final id in _pending.keys.toList()) {
        final row = _pending[id]!;
        try {
          await _request('/upload/$id', upload: row);
          _pending.remove(id);
          await File(row['path']).delete();
          if (outbox != null) await _job(id).delete();
        } catch (_) {
          if (_closed) break;
        }
      }
    } finally {
      _sending = false;
    }
  }

  void close() {
    _closed = true;
    _client.close(force: true);
  }
}
