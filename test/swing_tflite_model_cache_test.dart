import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:swingcapture/features/history/domain/services/swing_tflite_model_cache.dart';

void main() {
  late Directory tempDir;

  setUp(() async {
    tempDir = await Directory.systemTemp.createTemp('swing_tflite_cache_');
  });

  tearDown(() async {
    if (tempDir.existsSync()) {
      await tempDir.delete(recursive: true);
    }
  });

  test('keeps cache when asset bytes match', () async {
    final cacheFile = File('${tempDir.path}/swing_classifier.tflite');
    final bytes = Uint8List.fromList([1, 2, 3, 4]);
    await cacheFile.writeAsBytes(bytes);

    final replaced = await refreshCachedFileFromAsset(
      cacheFile: cacheFile,
      assetBytes: bytes,
    );

    expect(replaced, isFalse);
    expect(await cacheFile.readAsBytes(), bytes);
  });

  test('replaces cache when asset bytes differ', () async {
    final cacheFile = File('${tempDir.path}/swing_classifier.tflite');
    await cacheFile.writeAsBytes([1, 2, 3, 4]);
    final next = Uint8List.fromList([9, 8, 7]);

    final replaced = await refreshCachedFileFromAsset(
      cacheFile: cacheFile,
      assetBytes: next,
    );

    expect(replaced, isTrue);
    expect(await cacheFile.readAsBytes(), next);
  });
}
