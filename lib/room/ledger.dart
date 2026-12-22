import 'dart:convert';
import 'dart:io';
import 'dart:math';

typedef Row = Map<String, dynamic>;

String roomId() {
  final random = Random.secure();
  return List.generate(
    16,
    (_) => random.nextInt(256).toRadixString(16).padLeft(2, '0'),
  ).join();
}

int nowMs() => DateTime.now().millisecondsSinceEpoch;

// Keys are immutable. Display numbers live on the swing, never on an angle.
class Ledger {
  Ledger(this.root);
  final Directory root;
  File get _file => File('${root.path}/ledger.json');
  Row _state = {
    'hostId': roomId(),
    'groups': <String, dynamic>{},
    'swings': <String, dynamic>{},
    'next': 1,
  };
  String get hostId => _state['hostId'];
  Row get groups => _state['groups'];
  Row get swings => _state['swings'];
  String? get active => _state['active'];
  Future<void> _tail = Future.value();

  Future<void> open() async {
    await root.create(recursive: true);
    if (await _file.exists()) _state = jsonDecode(await _file.readAsString());
    if (_state['hostId'] == null || !await _file.exists()) {
      await _write(() {
        _state['hostId'] ??= roomId();
      });
    }
  }

  Future<T> _write<T>(T Function() change) {
    final job = _tail.then((_) async {
      final before = _state;
      _state = jsonDecode(jsonEncode(before));
      try {
        final result = change();
        final after = _state;
        _state = before;
        final temp = File('${_file.path}.new');
        await temp.writeAsString(jsonEncode(after), flush: true);
        await temp.rename(_file.path);
        _state = after;
        return result;
      } catch (_) {
        _state = before;
        rethrow;
      }
    });
    _tail = job.then<void>((_) {}, onError: (Object _) {});
    return job;
  }

  String resolve(String id) {
    while (groups[id]?['merged'] != null) {
      id = groups[id]['merged'];
    }
    if (groups[id] == null) throw StateError('组不存在');
    return id;
  }

  String _create() {
    final id = roomId();
    groups[id] = {
      'id': id,
      'index': _state['next']++,
      'name': '',
      'next': 1,
      'created': nowMs(),
    };
    _state['active'] = id;
    return id;
  }

  Future<void> clearActive() => _write(() {
    _state.remove('active');
  });
  Future<String> enter() => _write(_create);
  Future<void> suggest(String id, String? previous) => _write(() {
    if (groups[id] == null ||
        groups[id]['merged'] != null ||
        previous == null ||
        groups[previous] == null) {
      return;
    }
    final dest = resolve(previous);
    if (groups[dest]['index'] < groups[id]['index'] &&
        groups[id]['dismissed'] != true) {
      groups[id]['suggestion'] = dest;
    }
  });

  Future<void> edit(String action, String id, {String value = ''}) =>
      _write(() {
        if (action == 'new') {
          _create();
          return;
        }
        if (action == 'move') {
          final swing = swings[id];
          final dest = resolve(value);
          if (swing == null) throw StateError('挥杆不存在');
          if (swing['group'] != dest) {
            swing['group'] = dest;
            swing['number'] = groups[dest]['next']++;
          }
          return;
        }
        if (resolve(id) != id) throw StateError('组已合并');
        final group = groups[id];
        switch (action) {
          case 'select':
            _state['active'] = id;
          case 'name':
            if (value.trim().length > 48) throw StateError('名称过长');
            group['name'] = value.trim();
          case 'dismiss':
            group.remove('suggestion');
            group['dismissed'] = true;
          case 'merge':
            final dest = resolve(value);
            if (groups[dest]['index'] >= group['index']) {
              throw StateError('请将新组并入旧组');
            }
            final rows = swings.values.where((s) => s['group'] == id).toList()
              ..sort((a, b) => (a['number'] as int).compareTo(b['number']));
            for (final swing in rows) {
              swing['group'] = dest;
              swing['number'] = groups[dest]['next']++;
            }
            group['merged'] = dest;
            if (active == id) _state['active'] = dest;
            for (final g in groups.values) {
              if (g['suggestion'] == id) g['suggestion'] = dest;
              if (g['suggestion'] == g['id']) g.remove('suggestion');
            }
          default:
            throw StateError('未知操作');
        }
      });

  Future<String> begin(List<String> slots, int time) => _write(() {
    final group = active ?? _create();
    final id = roomId();
    swings[id] = {
      'id': id,
      'group': group,
      'number': groups[group]['next']++,
      'time': time,
      'expected': ['front', ...slots],
      'views': <String, dynamic>{},
    };
    return id;
  });

  Future<void> attach(
    String id,
    String slot,
    String path,
    int start,
    int duration,
  ) => _write(() {
    final s = swings[id];
    if (s == null ||
        !s['expected'].contains(slot) ||
        duration <= 0 ||
        duration > 20000 ||
        (start + duration - s['time']).abs() > 3500) {
      throw StateError('片段时间或机位不匹配');
    }
    s['views'][slot] ??= {'path': path, 'start': start, 'duration': duration};
  });

  Row publicSwing(String id) {
    final s = swings[id];
    final Row views = s['views'];
    final slots = ['left', 'front', 'right'].where(views.containsKey);
    final start = slots.fold<int>(
      0,
      (t, k) => max(t, views[k]['start'] as int),
    );
    final end = slots.fold<int>(
      1 << 60,
      (t, k) =>
          min(t, (views[k]['start'] as int) + (views[k]['duration'] as int)),
    );
    return {
      'id': id,
      'group': s['group'],
      'number': s['number'],
      'time': s['time'],
      'expected': s['expected'],
      'duration': views.isEmpty ? 0 : max(0, end - start),
      'views': [
        for (final k in slots)
          {
            'slot': k,
            'offset': start - views[k]['start'],
            'url': '/media/$id/$k',
          },
      ],
    };
  }

  Row browse() => {
    'active': active,
    'groups': [
      for (final g in groups.values)
        if (g['merged'] == null) g,
    ],
    'swings': [for (final id in swings.keys) publicSwing(id)],
  };
}
