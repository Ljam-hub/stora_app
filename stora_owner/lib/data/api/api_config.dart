import 'dart:convert';
import 'dart:io' show Platform;

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

/// Base URL for the Django REST API (`/api`).
///
/// Override at build/run time with:
/// `--dart-define=STORA_API_URL=http://192.168.x.x:8000/api`
///
/// On a physical Android phone over USB, also run:
/// `adb reverse tcp:8000 tcp:8000`
class ApiConfig {
  static const _envUrl = String.fromEnvironment('STORA_API_URL');

  /// Production cloud backend deployed on Render
  static const cloudUrl = 'https://stora-app-4hpz.onrender.com/api';

  /// Primary Wi-Fi LAN IP of host machine (192.168.254.103 / 105)
  static const lanUrl = 'http://192.168.254.103:8000/api';

  /// Secondary Wi-Fi LAN IP fallbacks
  static const altLanUrl = 'http://192.168.254.105:8000/api';
  static const altLanUrl2 = 'http://192.168.254.107:8000/api';

  static String? _customUrl;

  static String _baseUrl = _defaultUrl();

  static String get baseUrl => _baseUrl;

  /// Resolves any relative or full media URL to a complete, absolute URL using the active backend host.
  static String? resolveMediaUrl(String? url) {
    if (url == null) return null;
    final trimmed = url.trim();
    if (trimmed.isEmpty) return null;
    if (trimmed.startsWith('http://') || trimmed.startsWith('https://') || trimmed.startsWith('data:')) {
      return trimmed;
    }
    if (trimmed.startsWith('//')) {
      return 'https:$trimmed';
    }
    final host = baseUrl.replaceAll(RegExp(r'/api/?$'), '');
    return trimmed.startsWith('/') ? '$host$trimmed' : '$host/$trimmed';
  }

  static String _defaultUrl() {
    if (_customUrl != null && _customUrl!.isNotEmpty) return _customUrl!;
    if (_envUrl.isNotEmpty) return _envUrl;
    return cloudUrl;
  }

  static void setCustomUrl(String? url) {
    if (url == null || url.trim().isEmpty) {
      _customUrl = null;
    } else {
      var cleaned = url.trim();
      if (!cleaned.startsWith('http://') && !cleaned.startsWith('https://')) {
        cleaned = 'http://$cleaned';
      }
      if (!cleaned.endsWith('/api') && !cleaned.endsWith('/api/')) {
        cleaned = cleaned.endsWith('/') ? '${cleaned}api' : '$cleaned/api';
      }
      if (cleaned.endsWith('/')) {
        cleaned = cleaned.substring(0, cleaned.length - 1);
      }
      _customUrl = cleaned;
      _baseUrl = cleaned;
    }
    debugPrint('ApiConfig: customUrl set to: $_customUrl, baseUrl: $_baseUrl');
  }

  /// Windows Mobile Hotspot IP
  static const hotspotUrl = 'http://192.168.137.1:8000/api';

  static List<String> get candidates {
    final urls = <String>[];
    void add(String? url) {
      if (url != null && url.isNotEmpty && !urls.contains(url)) {
        urls.add(url);
      }
    }

    add(_customUrl);
    add(_envUrl);
    // Cloud URL has top priority so no local connection/PC is needed
    add(cloudUrl);
    if (!kIsWeb && Platform.isAndroid) {
      add('http://127.0.0.1:8000/api'); // ADB reverse port forwarding
      add('http://10.0.2.2:8000/api'); // Android Emulator default
      add(lanUrl); // Wi-Fi LAN IP
      add(altLanUrl);
      add(altLanUrl2);
      add(hotspotUrl);
      add('http://localhost:8000/api');
    } else {
      add('http://127.0.0.1:8000/api');
      add('http://localhost:8000/api');
      add(lanUrl);
      add(altLanUrl);
      add(altLanUrl2);
      add(hotspotUrl);
    }
    return urls;
  }


  /// Probes candidate hosts in parallel and selects the highest-priority reachable host.
  /// Returns `true` if a reachable host was found, `false` otherwise.
  static Future<bool> resolve({Set<String> excludeUrls = const {}}) async {
    final candidateList = List<String>.from(candidates)
        .where((u) => !excludeUrls.contains(u))
        .toList();
    if (candidateList.isEmpty) {
      return false;
    }
    debugPrint('ApiConfig: resolving across candidates: $candidateList');

    // Probe all candidates concurrently with a fast timeout
    final probeResults = await Future.wait(
      candidateList.map((url) async {
        final ok = await _reachable(url);
        return ok ? url : null;
      }),
    );

    // Pick highest-priority reachable URL
    for (final url in candidateList) {
      if (probeResults.contains(url)) {
        _baseUrl = url;
        debugPrint('ApiConfig: resolved baseUrl -> $_baseUrl');
        return true;
      }
    }

    if (excludeUrls.isEmpty) {
      _baseUrl = _customUrl ?? candidateList.first;
    }
    debugPrint('ApiConfig: fallback baseUrl -> $_baseUrl (server not answering)');
    return false;
  }

  static Future<bool> _reachable(String base) async {
    try {
      final cleanBase = base.endsWith('/') ? base.substring(0, base.length - 1) : base;
      final healthUri = Uri.parse('$cleanBase/health/');
      final res = await http
          .get(healthUri, headers: const {'Accept': 'application/json'})
          .timeout(const Duration(milliseconds: 3000));
      if (res.statusCode != 200) return false;
      final decoded = jsonDecode(res.body);
      if (decoded is Map<String, dynamic>) {
        if (decoded['status'] == 'ok' && decoded['database'] != 'unavailable') {
          return true;
        }
      }
      return false;
    } catch (_) {
      return false;
    }
  }
}
