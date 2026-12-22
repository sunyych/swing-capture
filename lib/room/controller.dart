import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:path_provider/path_provider.dart';

import 'host.dart';
import 'ledger.dart' as data;
import 'peer.dart';

class PracticeRoom extends ChangeNotifier {
  PracticeRoom(this.arm, this.capture, this.recording, this.allowed) {
    channel.setMethodCallHandler(_native);
  }
  static const channel = MethodChannel('swingcapture/room');
  final Future<bool> Function(bool) arm;
  final Future<void> Function() capture;
  final bool Function() recording;
  final bool Function() allowed;
  RoomHost? host;
  RoomPeer? peer;
  data.Ledger? _book;
  String status = '';
  String address = '';
  bool faces = false;
  bool _disposed = false;
  bool get active => host != null || peer != null;

  void _status(String value) {
    if (!_disposed && value != status) {
      status = value;
      notifyListeners();
    }
  }

  Future<Object?> _native(MethodCall call) async {
    final server = host;
    if (server == null) return null;
    if (call.method == 'enter') {
      final id = await server.db.enter();
      _status('新组已保存 · 第 ${server.db.groups[id]['index']} 组');
      return id;
    }
    if (call.method == 'suggest') {
      await server.db.suggest(call.arguments['id'], call.arguments['old']);
      _status('可能是旧学员，请在 iPad 上确认');
    }
    return null;
  }

  Future<data.Ledger> _ledger() async {
    if (_book != null) return _book!;
    final dir = await getApplicationSupportDirectory();
    final db = data.Ledger(Directory('${dir.path}/practice'));
    await db.open();
    return _book = db;
  }

  Future<void> _configure() => channel.invokeMethod('configure', {
    'active': active,
    'front': host != null,
    'faces': faces,
  });
  Future<void> erase() async {
    if (await channel.invokeMethod<bool>('erase') != true) {
      throw StateError('删除失败');
    }
    faces = false;
    _status('本机人脸特征已删除');
  }

  Future<void> start(bool recognition) async {
    if (active || !allowed()) throw StateError('请先关闭旧双机模式与 RTMP，保持录像页在前台');
    final db = await _ledger();
    final addresses = await NetworkInterface.list(
      type: InternetAddressType.IPv4,
    );
    final local = addresses
        .expand((i) => i.addresses)
        .where((a) => isPrivate(a.address))
        .toList();
    if (local.isEmpty) throw StateError('请连接局域网');
    final ip = local.firstWhere(
      (a) => addresses.any(
        (i) => i.name.startsWith('wlan') && i.addresses.contains(a),
      ),
      orElse: () => local.first,
    );
    await db.clearActive();
    final server = RoomHost(db, (action) async {
      if (!allowed()) throw StateError('请保持主控录像页在前台');
      if (action == 'capture') {
        await capture();
        return;
      }
      final on = action == 'start';
      if ((await arm(on)) != on) throw StateError('无法切换录像状态，请检查手机权限和缓冲状态');
    }, recording);
    await server.start(address: ip);
    host = server;
    faces = recognition;
    address = '${ip.address}:${server.port}';
    try {
      await _configure();
    } catch (_) {
      await stop();
      rethrow;
    }
    _status('主控已开启 · 等待入场');
  }

  static bool isPrivate(String ip) {
    final b = InternetAddress.tryParse(ip)?.rawAddress;
    return b != null &&
        b.length == 4 &&
        (b[0] == 10 ||
            b[0] == 192 && b[1] == 168 ||
            b[0] == 172 && b[1] >= 16 && b[1] <= 31);
  }

  Future<data.Row> _save(String path, int trigger) async {
    final reply = await channel.invokeMapMethod<String, dynamic>(
      'saveRoomClip',
      {'outputPath': path, 'triggerEpochMs': trigger},
    );
    if (reply == null) throw StateError('没有可保存的缓冲片段');
    return reply;
  }

  Future<String> saveFront(String path, int trigger) async {
    final server = host!;
    String? id;
    try {
      id = await server.trigger();
    } catch (_) {
      _status('建档失败，仍将保存本地录像');
    }
    final clip = await _save(path, trigger);
    if (id != null) {
      try {
        await server.attach(
          id,
          'front',
          clip['path'],
          clip['start'],
          clip['duration'],
        );
      } catch (_) {
        _status('录像已保存，分组索引写入失败');
      }
    }
    return clip['path'];
  }

  Future<void> join(String input, String role, String pin) async {
    if (active || !allowed()) throw StateError('请关闭旧双机模式与 RTMP');
    final uri = Uri.parse('http://${input.trim().replaceFirst('http://', '')}');
    if (!isPrivate(uri.host) || uri.userInfo.isNotEmpty) {
      throw StateError('请填写局域网地址');
    }
    final db = await _ledger();
    final client = RoomPeer(
      uri.hasPort ? uri : uri.replace(port: 8765),
      role,
      arm,
      (id) => _save('${db.root.path}/${id}_${data.roomId()}.mp4', data.nowMs()),
      _status,
    );
    client.outbox = db.root;
    client.isArmed = recording;
    peer = client;
    try {
      await _configure();
      await channelForCamera.invokeMethod('stopDetection');
      if (recording()) await arm(false);
      await client.connect(pin.trim());
      address = input;
      _status('副机已配对');
    } catch (_) {
      await stop();
      rethrow;
    }
  }

  static const channelForCamera = MethodChannel('swingcapture/capture');
  Future<void> stop() async {
    final server = host;
    final secondary = peer != null;
    peer?.close();
    host = null;
    peer = null;
    faces = false;
    await server?.stop();
    await _configure();
    if (secondary && !_disposed) {
      await channelForCamera.invokeMethod('startDetection');
    }
    _status('已断开');
  }

  @override
  void dispose() {
    _disposed = true;
    channel.setMethodCallHandler(null);
    peer?.close();
    unawaited(host?.stop());
    if (active) unawaited(channel.invokeMethod<void>('configure', {}));
    super.dispose();
  }
}

class RoomPanel extends StatefulWidget {
  const RoomPanel(this.room, {super.key});
  final PracticeRoom room;
  @override
  State<RoomPanel> createState() => _RoomPanelState();
}

class _RoomPanelState extends State<RoomPanel> {
  final address = TextEditingController();
  final pin = TextEditingController();
  bool consent = false, busy = false;
  String role = 'front', error = '';
  Timer? timer;
  @override
  void initState() {
    super.initState();
    timer = Timer.periodic(const Duration(seconds: 1), (_) {
      if (mounted) setState(() {});
    });
  }

  @override
  void dispose() {
    timer?.cancel();
    address.dispose();
    pin.dispose();
    super.dispose();
  }

  Future<void> run(Future<void> Function() task) async {
    if (busy) return;
    setState(() {
      busy = true;
      error = '';
    });
    try {
      await task();
    } catch (e) {
      error = e is StateError ? e.message : '连接失败，请检查权限、网络与配对码';
    } finally {
      if (mounted) {
        setState(() {
          busy = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final room = widget.room;
    final host = room.host;
    return SafeArea(
      child: SingleChildScrollView(
        padding: EdgeInsets.fromLTRB(
          20,
          8,
          20,
          20 + MediaQuery.viewInsetsOf(context).bottom,
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          mainAxisSize: MainAxisSize.min,
          children: [
            Text('多机位练习场', style: Theme.of(context).textTheme.headlineSmall),
            const SizedBox(height: 12),
            const Text(
              '仅在可信私人 Wi-Fi 使用。局域网 HTTP 不加密。配对码用后更新，同一角色重新配对会替换旧连接。请保持录像页在前台。',
            ),
            if (!room.active) ...[
              DropdownButton<String>(
                value: role,
                isExpanded: true,
                items: const [
                  DropdownMenuItem(value: 'front', child: Text('正面 · 主控手机')),
                  DropdownMenuItem(value: 'left', child: Text('左侧 · 副机')),
                  DropdownMenuItem(value: 'right', child: Text('右侧 · 副机')),
                ],
                onChanged: busy ? null : (v) => setState(() => role = v!),
              ),
              if (role == 'front') ...[
                const Text('按入场自动独立分组。仅在取得本人同意后开启人脸匹配。特征加密保存在本机，匹配只提示，不自动合并。'),
                CheckboxListTile(
                  value: consent,
                  title: const Text('已获同意，开启本机人脸匹配'),
                  onChanged: (v) => setState(() => consent = v!),
                ),
                FilledButton(
                  onPressed: busy ? null : () => run(() => room.start(consent)),
                  child: const Text('开启主控'),
                ),
              ] else ...[
                TextField(
                  controller: address,
                  decoration: const InputDecoration(
                    labelText: '主控地址，例如 192.168.1.20:8765',
                  ),
                ),
                TextField(
                  controller: pin,
                  keyboardType: TextInputType.number,
                  obscureText: true,
                  decoration: const InputDecoration(labelText: '对应机位的 8 位配对码'),
                ),
                FilledButton(
                  onPressed: busy
                      ? null
                      : () =>
                            run(() => room.join(address.text, role, pin.text)),
                  child: const Text('连接并允许主控启停录像、接收片段'),
                ),
              ],
            ] else ...[
              const SizedBox(height: 16),
              SelectableText(
                'http://${room.address}',
                style: Theme.of(context).textTheme.titleLarge,
              ),
              if (host != null) ...[
                for (final e in {
                  'control': 'iPad 控制',
                  'tv': '电视',
                  'left': '左机',
                  'right': '右机',
                }.entries)
                  ListTile(
                    dense: true,
                    title: Text(
                      '${e.value}  ${host.online(e.key) ? "在线" : ""}',
                    ),
                    trailing: SelectableText(
                      host.pins[e.key]!,
                      style: Theme.of(context).textTheme.titleLarge,
                    ),
                  ),
                Text(
                  '人脸提示${room.faces ? "已开启" : "已关闭"} · 已建 ${host.db.groups.length} 组',
                ),
              ],
              OutlinedButton(
                onPressed: busy ? null : () => run(room.stop),
                child: const Text('断开并作废配对凭证'),
              ),
            ],
            if (room.status.isNotEmpty) Text(room.status),
            if (error.isNotEmpty)
              Text(
                error,
                style: TextStyle(color: Theme.of(context).colorScheme.error),
              ),
            if (busy) const LinearProgressIndicator(),
            TextButton(
              onPressed: busy
                  ? null
                  : () async {
                      final yes = await showDialog<bool>(
                        context: context,
                        builder: (ctx) => AlertDialog(
                          title: const Text('删除本机全部人脸特征？'),
                          content: const Text('保留分组与视频，此操作不可撤销。'),
                          actions: [
                            TextButton(
                              onPressed: () => Navigator.pop(ctx),
                              child: const Text('取消'),
                            ),
                            TextButton(
                              onPressed: () => Navigator.pop(ctx, true),
                              child: const Text('删除'),
                            ),
                          ],
                        ),
                      );
                      if (yes == true && mounted) await run(room.erase);
                    },
              child: const Text('删除人脸特征'),
            ),
          ],
        ),
      ),
    );
  }
}
