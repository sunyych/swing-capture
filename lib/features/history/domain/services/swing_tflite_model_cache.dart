import 'dart:io';
import 'dart:typed_data';

bool cachedBytesMatch(Uint8List cached, Uint8List asset) {
  if (cached.length != asset.length) {
    return false;
  }
  for (var i = 0; i < cached.length; i++) {
    if (cached[i] != asset[i]) {
      return false;
    }
  }
  return true;
}

Future<bool> refreshCachedFileFromAsset({
  required File cacheFile,
  required Uint8List assetBytes,
}) async {
  if (cacheFile.existsSync()) {
    final cached = await cacheFile.readAsBytes();
    if (cachedBytesMatch(cached, assetBytes)) {
      return false;
    }
  }
  cacheFile.parent.createSync(recursive: true);
  await cacheFile.writeAsBytes(assetBytes, flush: true);
  return true;
}
