// In-memory LRU cache for aggregated stock-detail overview payloads.
// Keyed by API instance identity + normalized symbol so owner/session switches never leak data.
import 'dart:collection';

class StockOverviewCache {
  StockOverviewCache._();

  static const int maxEntries = 30;
  static const Duration ttl = Duration(minutes: 5);

  static final LinkedHashMap<String, _CacheEntry> _entries =
      LinkedHashMap<String, _CacheEntry>();

  static String _key(Object api, String symbol) =>
      '${identityHashCode(api)}:${symbol.trim().toUpperCase()}';

  static Map<String, dynamic>? get(Object api, String symbol) {
    final k = _key(api, symbol);
    final entry = _entries.remove(k);
    if (entry == null) return null;
    if (DateTime.now().difference(entry.cachedAt) > ttl) {
      return null;
    }
    // Re-insert at the tail to mark as most recently used.
    _entries[k] = entry;
    return entry.payload;
  }

  static void put(Object api, String symbol, Map<String, dynamic> payload) {
    final k = _key(api, symbol);
    _entries.remove(k);
    _entries[k] = _CacheEntry(payload: payload, cachedAt: DateTime.now());
    while (_entries.length > maxEntries) {
      _entries.remove(_entries.keys.first);
    }
  }

  static void invalidate(Object api, String symbol) {
    _entries.remove(_key(api, symbol));
  }

  static void clear() => _entries.clear();
}

class _CacheEntry {
  _CacheEntry({required this.payload, required this.cachedAt});

  final Map<String, dynamic> payload;
  final DateTime cachedAt;
}
