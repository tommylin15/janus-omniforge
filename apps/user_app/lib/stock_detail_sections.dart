// 個股頁改版核心分頁元件（2026-12-25 核定版）：
// - 安全評估（7 項確定性規則）
// - 股利（近 5 年填息統計＋歷年除息明細表）
// - 基本資料（簡潔單欄鍵值表＋近期法說會收合列）
// - 隨選 AI 助理抽屜（深色模式、4 個精選 Skill 快捷題）
import 'package:flutter/material.dart';

import 'final_visual_common.dart';

const Color _accentOrange = Color(0xFFE65A1E);
const Color _passGreen = Color(0xFF2E9B4E);
const Color _failRed = Color(0xFFD6453A);
const Color _borderLight = Color(0xFFE6ECF0);

String _fmtMaybeNum(Object? value, {int decimals = 2, String suffix = '', bool hideZero = false}) {
  final n = fvNumber(value);
  if (n == null || !n.isFinite || (hideZero && n == 0)) return '—';
  return '${n.toStringAsFixed(decimals)}$suffix';
}

String _shortDate(Object? raw) {
  final s = fvText(raw, missing: '');
  if (s.length >= 10) {
    return '${s.substring(2, 4)}/${s.substring(5, 7)}/${s.substring(8, 10)}';
  }
  return s.isEmpty ? '—' : s;
}

/// 視圖 4：安全評估（7 項確定性體質檢核，O / X / —）。
class FvSafetyAssessmentTab extends StatelessWidget {
  const FvSafetyAssessmentTab({required this.safety, super.key});

  final Map<String, dynamic> safety;

  @override
  Widget build(BuildContext context) {
    final checks = fvRows(safety['checks']).map(fvMap).toList();
    if (checks.isEmpty) {
      return fvBoundedState('安全評估資料尚未同步（將於下次盤後自動更新）');
    }
    final passed = fvInt(safety['passed_count']);
    final total = fvInt(safety['total_count']) == 0 ? 7 : fvInt(safety['total_count']);
    final grade = fvText(safety['grade'], missing: '一般');
    final toneColor = switch (grade) {
      '優良' => const Color(0xFF2E9B4E),
      '一般' => const Color(0xFF6B8FB5),
      _ => const Color(0xFFD67A3A),
    };

    return Container(
      key: const Key('stock-safety-tab-view'),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: _borderLight),
      ),
      child: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 20, 16, 16),
            child: Column(
              children: [
                Container(
                  width: 58,
                  height: 58,
                  decoration: BoxDecoration(
                    color: toneColor.withValues(alpha: 0.16),
                    borderRadius: BorderRadius.circular(20),
                  ),
                  child: Icon(
                    grade == '優良'
                        ? Icons.sentiment_very_satisfied_rounded
                        : grade == '一般'
                            ? Icons.sentiment_neutral_rounded
                            : Icons.sentiment_dissatisfied_rounded,
                    size: 38,
                    color: toneColor,
                  ),
                ),
                const SizedBox(height: 6),
                Text(
                  grade,
                  style: TextStyle(
                    color: toneColor,
                    fontSize: 16,
                    fontWeight: FontWeight.w800,
                  ),
                ),
                const SizedBox(height: 10),
                Row(
                  mainAxisAlignment: MainAxisAlignment.center,
                  children: [
                    for (var i = 0; i < total; i++)
                      Container(
                        width: 24,
                        height: 9,
                        margin: const EdgeInsets.symmetric(horizontal: 3),
                        decoration: BoxDecoration(
                          color: i < passed ? toneColor : const Color(0xFFE6EAEE),
                          borderRadius: BorderRadius.circular(5),
                        ),
                      ),
                  ],
                ),
                const SizedBox(height: 8),
                Text(
                  '符合以下 $total 項目中的 $passed 項',
                  style: const TextStyle(color: fvMuted, fontSize: 12.5),
                ),
              ],
            ),
          ),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 9),
            color: const Color(0xFFF1F4F7),
            child: const Row(
              children: [
                Expanded(
                  flex: 5,
                  child: Text('評估項目',
                      style: TextStyle(color: fvMuted, fontSize: 12, fontWeight: FontWeight.w700)),
                ),
                Expanded(
                  flex: 4,
                  child: Text('個股表現',
                      textAlign: TextAlign.center,
                      style: TextStyle(color: fvMuted, fontSize: 12, fontWeight: FontWeight.w700)),
                ),
                SizedBox(
                  width: 58,
                  child: Text('評估標準',
                      textAlign: TextAlign.center,
                      style: TextStyle(color: fvMuted, fontSize: 12, fontWeight: FontWeight.w700)),
                ),
              ],
            ),
          ),
          for (var i = 0; i < checks.length; i++) ...[
            if (i > 0) const Divider(height: 1, color: _borderLight),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 13),
              child: Row(
                children: [
                  Expanded(
                    flex: 5,
                    child: Text(
                      fvText(checks[i]['label']),
                      style: const TextStyle(color: fvInk, fontSize: 13.5, fontWeight: FontWeight.w600),
                    ),
                  ),
                  Expanded(
                    flex: 4,
                    child: Text(
                      fvText(checks[i]['display_value']),
                      textAlign: TextAlign.center,
                      style: const TextStyle(color: fvInk, fontSize: 13.5, fontWeight: FontWeight.w700),
                    ),
                  ),
                  SizedBox(
                    width: 58,
                    child: Center(
                      child: switch (fvText(checks[i]['status'], missing: 'insufficient_data')) {
                        'pass' => const Text(
                            '○',
                            style: TextStyle(color: _passGreen, fontSize: 22, fontWeight: FontWeight.w900),
                          ),
                        'fail' => const Text(
                            '✕',
                            style: TextStyle(color: _failRed, fontSize: 20, fontWeight: FontWeight.w900),
                          ),
                        _ => const Text(
                            '—',
                            style: TextStyle(color: fvMuted, fontSize: 18, fontWeight: FontWeight.w700),
                          ),
                      },
                    ),
                  ),
                ],
              ),
            ),
          ],
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 4, 14, 12),
            child: Text(
              '確定性規則評估（基準日 ${fvText(safety['as_of_date'])}）；官方歷史不足之項目以「—」誠實標示。',
              style: const TextStyle(color: fvMuted, fontSize: 10.5),
            ),
          ),
        ],
      ),
    );
  }
}

/// 視圖 6：股利（單一合併視圖：填息與連配息 KPI＋完整除權息明細表）。
class FvDividendTab extends StatelessWidget {
  const FvDividendTab({required this.dividends, super.key});

  final Map<String, dynamic> dividends;

  @override
  Widget build(BuildContext context) {
    final fillRate = fvNumber(dividends['fill_rate_5y_pct']);
    final avgFillDays = fvNumber(dividends['avg_fill_days_5y']);
    final consecYears = fvInt(dividends['consecutive_dividend_years']);
    final history = fvRows(dividends['history']).map(fvMap).toList();

    return Container(
      key: const Key('stock-dividend-tab-view'),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: _borderLight),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(12, 14, 12, 14),
            child: Row(
              children: [
                Expanded(
                  child: _kpiBox(
                    '填息機率(近5年)',
                    fillRate == null ? '—' : '${fillRate.toStringAsFixed(0)}%',
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: _kpiBox(
                    '平均填息(近5年)',
                    avgFillDays == null
                        ? '—'
                        : '${avgFillDays.toStringAsFixed(avgFillDays % 1 == 0 ? 0 : 1)} 天',
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: _kpiBox(
                    '連續配息',
                    consecYears > 0 ? '$consecYears 年' : '—',
                  ),
                ),
              ],
            ),
          ),
          if (history.isEmpty)
            const Padding(
              padding: EdgeInsets.all(18),
              child: Center(
                child: Text('尚無除權息紀錄', style: TextStyle(color: fvMuted, fontSize: 13)),
              ),
            )
          else
            SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: ConstrainedBox(
                constraints: const BoxConstraints(minWidth: 360),
                child: Table(
                  defaultColumnWidth: const IntrinsicColumnWidth(),
                  children: [
                    TableRow(
                      decoration: const BoxDecoration(color: Color(0xFF6F7C86)),
                      children: [
                        for (final h in const ['除權息日', '現金', '股票', '參考價', '填息', '發放日'])
                          Padding(
                            padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 8),
                            child: Text(
                              h,
                              textAlign: TextAlign.center,
                              style: const TextStyle(
                                color: Colors.white,
                                fontSize: 11.5,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                          ),
                      ],
                    ),
                    for (var i = 0; i < history.length; i++)
                      TableRow(
                        decoration: BoxDecoration(
                          color: i.isEven ? Colors.white : const Color(0xFFF8FAFB),
                        ),
                        children: [
                          for (final v in [
                            _shortDate(history[i]['ex_date']),
                            _fmtMaybeNum(history[i]['cash_dividend_per_share'], hideZero: true),
                            _fmtMaybeNum(history[i]['stock_dividend_ratio'], decimals: 3, hideZero: true),
                            _fmtMaybeNum(history[i]['ex_reference_price']),
                            switch (fvText(history[i]['fill_status'], missing: '')) {
                              'filled' => '${fvText(history[i]['fill_days'])}天',
                              'unfilled' => '未填',
                              'upcoming' => '待除',
                              _ => '—',
                            },
                            _shortDate(history[i]['payment_date']),
                          ])
                            Padding(
                              padding: const EdgeInsets.symmetric(vertical: 10, horizontal: 8),
                              child: Text(
                                v,
                                textAlign: TextAlign.center,
                                style: const TextStyle(color: fvInk, fontSize: 12),
                              ),
                            ),
                        ],
                      ),
                  ],
                ),
              ),
            ),
          Padding(
            padding: const EdgeInsets.fromLTRB(12, 8, 12, 12),
            child: Text(
              '資料基準日：${fvText(dividends['as_of_date'])} · 來源：TWSE/TPEx 官方除權息紀錄與已發布日 K（以除息前一日收盤價認定填息）。',
              style: const TextStyle(color: fvMuted, fontSize: 10.5),
            ),
          ),
        ],
      ),
    );
  }

  Widget _kpiBox(String label, String value) => Container(
        padding: const EdgeInsets.fromLTRB(8, 10, 8, 8),
        decoration: BoxDecoration(
          color: const Color(0xFFF8FAFC),
          borderRadius: BorderRadius.circular(10),
          border: const Border(bottom: BorderSide(color: _accentOrange, width: 2.5)),
        ),
        child: Column(
          children: [
            Text(
              label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(color: fvMuted, fontSize: 11),
            ),
            const SizedBox(height: 4),
            FittedBox(
              fit: BoxFit.scaleDown,
              child: Text(
                value,
                style: const TextStyle(
                  color: Color(0xFF1A2A3A),
                  fontSize: 20,
                  fontWeight: FontWeight.w900,
                ),
              ),
            ),
          ],
        ),
      );
}

/// 視圖 8：基本資料（簡潔單欄鍵值表＋近期法說會收合列）。
class FvCompanyProfileTable extends StatelessWidget {
  const FvCompanyProfileTable({
    required this.profile,
    required this.financialRatios,
    required this.conferences,
    required this.safety,
    this.peerPe = const <String, dynamic>{},
    this.valuation = const <String, dynamic>{},
    this.dividends = const <String, dynamic>{},
    this.priceAsOfDate,
    this.latestClose,
    super.key,
  });

  final Map<String, dynamic> profile;
  final Map<String, dynamic> financialRatios;
  final Map<String, dynamic> conferences;
  final Map<String, dynamic> safety;
  final Map<String, dynamic> peerPe;
  final Map<String, dynamic> valuation;
  final Map<String, dynamic> dividends;
  final String? priceAsOfDate;
  final double? latestClose;

  @override
  Widget build(BuildContext context) {
    final capitalTwd = fvNumber(profile['paid_in_capital_twd']);
    final capitalYi = capitalTwd != null && capitalTwd > 0
        ? '${(capitalTwd / 1e8).toStringAsFixed(1)} 億'
        : '—';
    final issuedShares = fvNumber(profile['issued_shares']);
    final marketCapYi = (issuedShares != null &&
            issuedShares > 0 &&
            latestClose != null &&
            latestClose! > 0)
        ? '${(issuedShares * latestClose! / 1e8).toStringAsFixed(0)} 億'
        : '—';
    final listingRaw = fvText(profile['listing_date'], missing: '');
    final listingDate = DateTime.tryParse(listingRaw);
    final yearsListed = listingDate == null
        ? '—'
        : '${((DateTime.now().difference(listingDate).inDays) / 365.25).clamp(0, 200).toStringAsFixed(0)} 年';
    final marketRaw = fvText(profile['market']);
    final marketLabel = switch (marketRaw) {
      'TWSE' => '上市',
      'TPEX' => '上櫃',
      _ => marketRaw,
    };
    final latestRatio = fvMap(financialRatios['latest']);
    final bvps = fvNumber(latestRatio['book_value_per_share']);
    final pb = (latestClose != null && bvps != null && bvps > 0)
        ? (latestClose! / bvps)
        : null;
    final peerPeNum = fvNumber(peerPe['symbol_pe']);
    final valPeNum = fvNumber(valuation['pe_ratio']);
    final pe = (peerPeNum != null && peerPeNum > 0)
        ? peerPeNum
        : ((valPeNum != null && valPeNum > 0) ? valPeNum : null);
    final yieldCheck = fvRows(safety['checks'])
        .map(fvMap)
        .firstWhere((c) => c['rule_id'] == 'cash_yield_gt_4', orElse: () => {});
    final yieldText = fvText(yieldCheck['display_value'], missing: '—');

    final profileAsOf = fvText(profile['as_of_date'], missing: '');
    final priceAsOf = fvText(priceAsOfDate, missing: '');
    final peAsOf = fvText(peerPe['as_of_date'], missing: '').isNotEmpty
        ? fvText(peerPe['as_of_date'], missing: '')
        : fvText(valuation['as_of_date'], missing: '');
    final finPeriod = fvText(latestRatio['period'], missing: '');
    final finAsOf = fvText(financialRatios['as_of_date'], missing: '');
    final divAsOf = fvText(dividends['as_of_date'], missing: '').isNotEmpty
        ? fvText(dividends['as_of_date'], missing: '')
        : fvText(safety['as_of_date'], missing: '');
    final pbDateHint = [
      if (priceAsOf.isNotEmpty) priceAsOf,
      if (finPeriod.isNotEmpty) finPeriod,
    ].join(' / ');
    final yieldDateHint = priceAsOf.isNotEmpty
        ? '基準日 $priceAsOf'
        : (divAsOf.isNotEmpty ? '基準日 $divAsOf' : '');

    final rows = <(String, String, String)>[
      ('產業', fvText(profile['industry_name']), ''),
      ('營業項目', fvText(profile['business_summary'], missing: '—'), ''),
      ('上市/上櫃', marketLabel, ''),
      (
        '上市上櫃年數',
        yearsListed,
        listingRaw.isNotEmpty ? '$listingRaw 掛牌' : '',
      ),
      (
        '股本',
        capitalYi,
        profileAsOf.isNotEmpty ? '基準日 $profileAsOf' : '',
      ),
      (
        '市值',
        marketCapYi,
        priceAsOf.isNotEmpty ? '收盤日 $priceAsOf' : '',
      ),
      (
        '本益比',
        pe == null ? '—' : '${pe.toStringAsFixed(2)} 倍',
        peAsOf.isNotEmpty ? '基準日 $peAsOf' : '',
      ),
      (
        '淨值',
        bvps == null ? '—' : '${bvps.toStringAsFixed(2)} 元',
        finPeriod.isNotEmpty
            ? '財報 $finPeriod'
            : (finAsOf.isNotEmpty ? '基準日 $finAsOf' : ''),
      ),
      (
        '股價淨值比',
        pb == null ? '—' : '${pb.toStringAsFixed(2)} 倍',
        pbDateHint,
      ),
      ('最新殖利率', yieldText, yieldDateHint),
    ];

    final baselineParts = <String>[
      if (profileAsOf.isNotEmpty) '基本資料 $profileAsOf',
      if (priceAsOf.isNotEmpty) '股價 $priceAsOf',
      if (peAsOf.isNotEmpty) '本益比 $peAsOf',
      if (finPeriod.isNotEmpty || finAsOf.isNotEmpty)
        '財報 ${finPeriod.isNotEmpty ? finPeriod : finAsOf}${finPeriod.isNotEmpty && finAsOf.isNotEmpty ? '（同步 $finAsOf）' : ''}',
      if (divAsOf.isNotEmpty) '股利 $divAsOf',
    ];
    final confEvents = fvRows(conferences['events']).map(fvMap).toList();

    return Column(
      key: const Key('stock-profile-table-view'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Container(
          decoration: BoxDecoration(
            color: Colors.white,
            borderRadius: BorderRadius.circular(14),
            border: Border.all(color: _borderLight),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              for (var i = 0; i < rows.length; i++) ...[
                if (i > 0) const Divider(height: 1, color: _borderLight),
                Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      SizedBox(
                        width: 122,
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              rows[i].$1,
                              style: const TextStyle(color: fvMuted, fontSize: 13),
                            ),
                            if (rows[i].$3.isNotEmpty) ...[
                              const SizedBox(height: 2),
                              Text(
                                rows[i].$3,
                                style: const TextStyle(
                                  color: fvMuted,
                                  fontSize: 10,
                                  height: 1.2,
                                ),
                              ),
                            ],
                          ],
                        ),
                      ),
                      Expanded(
                        child: Text(
                          rows[i].$2,
                          textAlign: TextAlign.right,
                          style: const TextStyle(
                            color: fvInk,
                            fontSize: 13.5,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ],
              if (baselineParts.isNotEmpty) ...[
                const Divider(height: 1, color: _borderLight),
                Padding(
                  padding: const EdgeInsets.fromLTRB(14, 9, 14, 11),
                  child: Text(
                    '各類資料基準日：${baselineParts.join(' · ')}',
                    key: const Key('stock-profile-baseline-dates'),
                    style: const TextStyle(
                      color: fvMuted,
                      fontSize: 10,
                      height: 1.45,
                    ),
                  ),
                ),
              ],
            ],
          ),
        ),
        if (confEvents.isNotEmpty) ...[
          const SizedBox(height: 10),
          Container(
            decoration: BoxDecoration(
              color: Colors.white,
              borderRadius: BorderRadius.circular(14),
              border: Border.all(color: _borderLight),
            ),
            child: ExpansionTile(
              tilePadding: const EdgeInsets.symmetric(horizontal: 14),
              title: Text(
                '近期法說會與重大公告（最新 ${confEvents.take(5).length} 筆）',
                style: const TextStyle(color: fvInk, fontSize: 13.5, fontWeight: FontWeight.w700),
              ),
              children: [
                for (final ev in confEvents.reversed.take(5))
                  ListTile(
                    dense: true,
                    title: Text(fvText(ev['subject']), style: const TextStyle(fontSize: 12.5)),
                    subtitle: Text(fvText(ev['conference_date']), style: const TextStyle(fontSize: 11)),
                  ),
              ],
            ),
          ),
        ],
      ],
    );
  }
}

/// ETF 專用「基本資料」視圖：持股策略｜持股內容｜變化公告（三張簡潔卡片）。
class FvEtfProfileView extends StatelessWidget {
  const FvEtfProfileView({
    required this.symbol,
    required this.stockName,
    required this.etfProfile,
    required this.dividends,
    super.key,
  });

  final String symbol;
  final String stockName;
  final Map<String, dynamic> etfProfile;
  final Map<String, dynamic> dividends;

  Widget _sectionCard({
    required String title,
    required IconData icon,
    required Widget child,
  }) =>
      Container(
        margin: const EdgeInsets.only(bottom: 10),
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(
          color: Colors.white,
          borderRadius: BorderRadius.circular(14),
          border: Border.all(color: _borderLight),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Icon(icon, color: _accentOrange, size: 18),
                const SizedBox(width: 7),
                Text(
                  title,
                  style: const TextStyle(
                    color: fvInk,
                    fontSize: 15,
                    fontWeight: FontWeight.w800,
                  ),
                ),
              ],
            ),
            const SizedBox(height: 10),
            child,
          ],
        ),
      );

  Widget _kvRow(String label, String value) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 6),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SizedBox(
              width: 96,
              child: Text(label, style: const TextStyle(color: fvMuted, fontSize: 12.5)),
            ),
            Expanded(
              child: Text(
                value,
                textAlign: TextAlign.right,
                style: const TextStyle(
                  color: fvInk,
                  fontSize: 13,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ),
          ],
        ),
      );

  @override
  Widget build(BuildContext context) {
    final strategy = fvMap(etfProfile['strategy']);
    final holdings = fvMap(etfProfile['holdings']);
    final topHoldings = fvRows(holdings['top_holdings']).map(fvMap).toList();
    final announcements = fvMap(etfProfile['announcements']);
    final annItems = fvRows(announcements['items']).map(fvMap).toList();

    final fillRate = fvNumber(dividends['fill_rate_5y_pct']);
    final consecYears = fvInt(dividends['consecutive_dividend_years']);
    final expensePct = fvNumber(strategy['expense_ratio_pct']);
    final strategySummary = fvText(strategy['strategy_summary'], missing: '');
    final trackingIndex = fvText(strategy['tracking_index'], missing: '');
    final issuer = fvText(strategy['issuer'], missing: '');
    final listingDate = fvText(strategy['listing_date'], missing: '');
    final divFreq = fvText(strategy['dividend_frequency'], missing: '');

    return Column(
      key: const Key('stock-etf-profile-view'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _sectionCard(
          title: '持股策略',
          icon: Icons.track_changes_outlined,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              _kvRow('商品名稱', '$stockName（$symbol）'),
              const Divider(height: 1, color: _borderLight),
              _kvRow('追蹤指數', trackingIndex.isNotEmpty ? trackingIndex : '待同步'),
              const Divider(height: 1, color: _borderLight),
              _kvRow('發行投信', issuer.isNotEmpty ? issuer : '待同步'),
              if (listingDate.isNotEmpty) ...[
                const Divider(height: 1, color: _borderLight),
                _kvRow('上市日期', listingDate),
              ],
              if (expensePct != null) ...[
                const Divider(height: 1, color: _borderLight),
                _kvRow('內扣費用率', '${expensePct.toStringAsFixed(2)}%'),
              ],
              const Divider(height: 1, color: _borderLight),
              _kvRow('配息頻率', divFreq.isNotEmpty ? divFreq : '—'),
              const Divider(height: 1, color: _borderLight),
              _kvRow(
                '近5年填息 / 連配',
                '${fillRate == null ? '—' : '${fillRate.toStringAsFixed(0)}%'} / ${consecYears > 0 ? '$consecYears年' : '—'}',
              ),
              if (strategySummary.isNotEmpty) ...[
                const SizedBox(height: 8),
                Text(
                  strategySummary,
                  style: const TextStyle(color: fvInk, fontSize: 12.5, height: 1.5),
                ),
              ] else if (trackingIndex.isEmpty && issuer.isEmpty) ...[
                const SizedBox(height: 8),
                const Text(
                  '官方追蹤指數與選股策略待接入盤後同步（來源：TWSE t187ap47_L／投信官方）。',
                  style: TextStyle(color: fvMuted, fontSize: 11.5, height: 1.4),
                ),
              ],
              if (fvText(etfProfile['as_of_date'], missing: '').isNotEmpty ||
                  fvText(dividends['as_of_date'], missing: '').isNotEmpty) ...[
                const SizedBox(height: 8),
                Text(
                  '資料基準日：${[
                    if (fvText(etfProfile['as_of_date'], missing: '').isNotEmpty)
                      '基本資料 ${fvText(etfProfile['as_of_date'])}',
                    if (fvText(dividends['as_of_date'], missing: '').isNotEmpty)
                      '股利 ${fvText(dividends['as_of_date'])}',
                  ].join(' · ')}',
                  style: const TextStyle(color: fvMuted, fontSize: 10),
                ),
              ],
            ],
          ),
        ),
        _sectionCard(
          title: '持股內容（成分股權重）',
          icon: Icons.pie_chart_outline,
          child: topHoldings.isEmpty
              ? const Text(
                  'ETF 成分股明細待接入盤後同步（來源：投信投顧公會／投信每日揭露）；資料就緒後將顯示前大成分股與權重分布。',
                  style: TextStyle(color: fvMuted, fontSize: 12, height: 1.45),
                )
              : Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    if (fvText(holdings['as_of_date'], missing: '').isNotEmpty)
                      Padding(
                        padding: const EdgeInsets.only(bottom: 8),
                        child: Text(
                          '資料基準：${fvText(holdings['as_of_date'])}${holdings['total_count'] != null ? ' · 共 ${fvInt(holdings['total_count'])} 檔' : ''}${fvText(holdings['source'], missing: '') == 'moneydj' ? ' · 來源：MoneyDJ（第三方）' : ''}',
                          style: const TextStyle(color: fvMuted, fontSize: 11),
                        ),
                      ),
                    for (var i = 0; i < topHoldings.length; i++) ...[
                      if (i > 0) const SizedBox(height: 8),
                      Builder(
                        builder: (_) {
                          final h = topHoldings[i];
                          final w = fvNumber(h['weight_pct']) ?? 0;
                          return Column(
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [
                              Row(
                                children: [
                                  Expanded(
                                    child: Text(
                                      '${fvText(h['name'], missing: fvText(h['symbol']))} ${fvText(h['symbol'], missing: '')}'.trim(),
                                      maxLines: 1,
                                      overflow: TextOverflow.ellipsis,
                                      style: const TextStyle(
                                        color: fvInk,
                                        fontSize: 13,
                                        fontWeight: FontWeight.w700,
                                      ),
                                    ),
                                  ),
                                  Text(
                                    '${w.toStringAsFixed(2)}%',
                                    style: const TextStyle(
                                      color: fvInk,
                                      fontSize: 12.5,
                                      fontWeight: FontWeight.w800,
                                    ),
                                  ),
                                ],
                              ),
                              const SizedBox(height: 3),
                              ClipRRect(
                                borderRadius: BorderRadius.circular(4),
                                child: LinearProgressIndicator(
                                  value: (w / 100).clamp(0.0, 1.0),
                                  minHeight: 6,
                                  backgroundColor: const Color(0xFFF1F4F7),
                                  valueColor: const AlwaysStoppedAnimation<Color>(_accentOrange),
                                ),
                              ),
                            ],
                          );
                        },
                      ),
                    ],
                  ],
                ),
        ),
        _sectionCard(
          title: '變化公告（成分股調整與重大公告）',
          icon: Icons.campaign_outlined,
          child: annItems.isEmpty
              ? Text(
                  fvText(holdings['status'], missing: '') == 'available'
                      ? '近期無成分股權重重大變動（每日盤後自動比對快照）。'
                      : '近期無已同步之成分股調整或重大公告（來源：臺灣指數公司／MOPS 公開資訊觀測站）。',
                  style: const TextStyle(color: fvMuted, fontSize: 12, height: 1.45),
                )
              : Column(
                  children: [
                    for (var i = 0; i < annItems.length; i++) ...[
                      if (i > 0) const Divider(height: 12, color: _borderLight),
                      Row(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Container(
                            padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                            decoration: BoxDecoration(
                              color: const Color(0xFFF8EDE8),
                              borderRadius: BorderRadius.circular(6),
                            ),
                            child: Text(
                              fvText(annItems[i]['category'], missing: '公告'),
                              style: const TextStyle(
                                color: _accentOrange,
                                fontSize: 10.5,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                          ),
                          const SizedBox(width: 8),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  fvText(annItems[i]['title']),
                                  style: const TextStyle(
                                    color: fvInk,
                                    fontSize: 13,
                                    fontWeight: FontWeight.w600,
                                  ),
                                ),
                                if (fvText(annItems[i]['date'], missing: '').isNotEmpty)
                                  Text(
                                    fvText(annItems[i]['date']),
                                    style: const TextStyle(color: fvMuted, fontSize: 11),
                                  ),
                              ],
                            ),
                          ),
                        ],
                      ),
                    ],
                  ],
                ),
        ),
      ],
    );
  }
}

/// 視圖 9：隨選 AI 助理服務抽屜（深色模式、4 大精選 Skill、接通 /api/v1/me/ai-assistant/ask）。
class FvAiAssistantSheet extends StatefulWidget {
  const FvAiAssistantSheet({
    required this.api,
    required this.symbol,
    required this.stockName,
    required this.safety,
    required this.dividends,
    required this.header,
    super.key,
  });

  final dynamic api;
  final String symbol;
  final String stockName;
  final Map<String, dynamic> safety;
  final Map<String, dynamic> dividends;
  final Map<String, dynamic> header;

  @override
  State<FvAiAssistantSheet> createState() => _FvAiAssistantSheetState();
}

class _FvAiAssistantSheetState extends State<FvAiAssistantSheet> {
  final TextEditingController _input = TextEditingController();
  late String _replyText;
  String _activeSkill = 'overview';
  String _modeLabel = '確定性摘要';
  bool _loading = false;
  int _followUpBatch = 0;
  bool? _feedbackUp;
  List<String> _followUps = const [
    '最近為什麼漲？為什麼跌？',
    'K線與均線重點是什麼？',
    '最新營收、EPS 與體質評估重點？',
    '一句話看多空關鍵／風險與失效條件',
  ];

  static const _followUpPools = <List<String>>[
    [
      '最近為什麼漲？為什麼跌？',
      'K線與均線重點是什麼？',
      '最新營收、EPS 與體質評估重點？',
    ],
    [
      '一句話看多空關鍵／風險與失效條件',
      '這檔近 5 年填息與配息穩定嗎？',
      '目前的本業佔比與 ROA 有哪些留意點？',
    ],
  ];

  @override
  void initState() {
    super.initState();
    _replyText = _buildDeterministicPreview('overview');
  }

  @override
  void dispose() {
    _input.dispose();
    super.dispose();
  }

  String _skillForQuestion(String text) {
    if (text.contains('為什麼漲') || text.contains('為什麼跌')) return 'change';
    if (text.contains('K線') || text.contains('均線')) return 'technical';
    if (text.contains('營收') || text.contains('EPS') || text.contains('體質') || text.contains('填息') || text.contains('ROA')) return 'safety';
    if (text.contains('多空') || text.contains('失效條件')) return 'bull_bear';
    return 'custom';
  }

  String _buildDeterministicPreview(String skill) {
    final name = widget.stockName;
    final close = fvText(widget.header['close'], missing: '—');
    final pct = fvNumber(widget.header['change_percent']);
    final pctText = pct == null ? '—' : '${(pct * 100).toStringAsFixed(2)}%';
    final passed = fvInt(widget.safety['passed_count']);
    final total = fvInt(widget.safety['total_count']) == 0 ? 7 : fvInt(widget.safety['total_count']);
    final grade = fvText(widget.safety['grade'], missing: '一般');
    final fillRate = fvNumber(widget.dividends['fill_rate_5y_pct']);
    final fillText = fillRate == null ? '資料不足' : '${fillRate.toStringAsFixed(0)}%';
    return '依最新確定性資料摘要：$name（${widget.symbol}）最新報價 $close 元（$pctText），'
        '安全評估符合 $passed/$total 項（$grade），近 5 年填息率 $fillText。\n'
        '點選下方 Skill 或直接提問，立即呼叫隨選 AI 助理（已停用盤後批次抓取）。';
  }

  Future<void> _askSkill(String skill, {String question = ''}) async {
    if (_loading) return;
    setState(() {
      _activeSkill = skill;
      _loading = true;
      _feedbackUp = null;
    });
    try {
      final res = fvMap(
        await widget.api
            .post('/api/v1/me/ai-assistant/ask', {
              'symbol': widget.symbol,
              'skill': skill,
              'question': question,
              'stream': false,
            })
            .timeout(const Duration(seconds: 45)),
      );
      if (!mounted) return;
      final answer = fvText(res['answer'], missing: '');
      final mode = fvText(res['mode'], missing: 'deterministic_fallback');
      final remoteFollowUps = fvRows(res['follow_ups'])
          .map((e) => e.toString().trim())
          .where((e) => e.isNotEmpty)
          .toList();
      setState(() {
        _replyText = answer.isNotEmpty ? answer : _buildDeterministicPreview(skill);
        _modeLabel = switch (mode) {
          'ai_assistant' => 'AI 助理',
          'cache_hit' => '快取秒回',
          _ => '確定性摘要',
        };
        if (remoteFollowUps.isNotEmpty) _followUps = remoteFollowUps;
      });
    } catch (err) {
      if (!mounted) return;
      final msg = err.toString().contains('429')
          ? '今日 AI 助理提問次數已達上限，請明日再試或先檢視確定性數據分頁。'
          : '暫時無法連線 AI 助理，已顯示確定性摘要：\n${_buildDeterministicPreview(skill)}';
      setState(() {
        _replyText = msg;
        _modeLabel = '確定性摘要';
      });
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final bottomInset = MediaQuery.viewInsetsOf(context).bottom;
    final visibleFollowUps = _followUps.isNotEmpty && _followUpBatch == 0
        ? _followUps.take(3).toList()
        : _followUpPools[_followUpBatch % _followUpPools.length];

    return Container(
      key: const Key('ai-assistant-sheet'),
      padding: EdgeInsets.fromLTRB(16, 12, 16, 14 + bottomInset),
      decoration: const BoxDecoration(
        color: Color(0xFF1A1A1C),
        borderRadius: BorderRadius.vertical(top: Radius.circular(22)),
      ),
      child: SafeArea(
        top: false,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Row(
                children: [
                  const Icon(Icons.info_outline, color: Colors.white54, size: 20),
                  const Spacer(),
                  const Text(
                    'AI 助理',
                    style: TextStyle(color: Colors.white, fontSize: 16, fontWeight: FontWeight.w800),
                  ),
                  const SizedBox(width: 8),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                    decoration: BoxDecoration(
                      color: const Color(0xFF2D2D32),
                      borderRadius: BorderRadius.circular(10),
                    ),
                    child: Text(
                      '${widget.stockName} ${widget.symbol}',
                      style: const TextStyle(color: Colors.white70, fontSize: 11.5),
                    ),
                  ),
                  const Spacer(),
                  IconButton(
                    onPressed: () => Navigator.of(context).pop(),
                    icon: const Icon(Icons.close, color: Colors.white70),
                  ),
                ],
              ),
              const SizedBox(height: 8),
              Container(
                padding: const EdgeInsets.all(14),
                decoration: BoxDecoration(
                  color: const Color(0xFF26262A),
                  borderRadius: BorderRadius.circular(14),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    if (_loading)
                      const Padding(
                        padding: EdgeInsets.symmetric(vertical: 8),
                        child: Row(
                          children: [
                            SizedBox(
                              width: 16,
                              height: 16,
                              child: CircularProgressIndicator(
                                strokeWidth: 2,
                                color: _accentOrange,
                              ),
                            ),
                            SizedBox(width: 10),
                            Text('正在分析確定性數據…',
                                style: TextStyle(color: Colors.white70, fontSize: 13)),
                          ],
                        ),
                      )
                    else
                      Text(
                        _replyText,
                        style: const TextStyle(color: Colors.white, fontSize: 13.5, height: 1.5),
                      ),
                    const SizedBox(height: 6),
                    Row(
                      mainAxisAlignment: MainAxisAlignment.end,
                      children: [
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                          decoration: BoxDecoration(
                            color: const Color(0xFF34343A),
                            borderRadius: BorderRadius.circular(8),
                          ),
                          child: Text(
                            _modeLabel,
                            style: const TextStyle(color: Colors.white60, fontSize: 10.5),
                          ),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 12),
              const Text('延伸議題（4 大精選 Skill）', style: TextStyle(color: Colors.white60, fontSize: 12)),
              const SizedBox(height: 8),
              for (final item in const [
                ('change', '最近為什麼漲？為什麼跌？'),
                ('technical', 'K線與均線重點是什麼？'),
                ('safety', '最新營收、EPS 與體質評估重點？'),
                ('bull_bear', '一句話看多空關鍵／風險與失效條件'),
              ])
                Padding(
                  padding: const EdgeInsets.only(bottom: 7),
                  child: InkWell(
                    key: Key('ai-skill-chip-${item.$1}'),
                    borderRadius: BorderRadius.circular(12),
                    onTap: _loading ? null : () => _askSkill(item.$1, question: item.$2),
                    child: Container(
                      padding: const EdgeInsets.symmetric(horizontal: 13, vertical: 10),
                      decoration: BoxDecoration(
                        color: _activeSkill == item.$1
                            ? const Color(0xFF3A3028)
                            : const Color(0xFF26262A),
                        borderRadius: BorderRadius.circular(12),
                        border: Border.all(
                          color: _activeSkill == item.$1 ? _accentOrange : Colors.transparent,
                        ),
                      ),
                      child: Row(
                        children: [
                          Expanded(
                            child: Text(
                              item.$2,
                              style: const TextStyle(color: Colors.white, fontSize: 13),
                            ),
                          ),
                          const Icon(Icons.chevron_right, color: Colors.white38, size: 18),
                        ],
                      ),
                    ),
                  ),
                ),
              const SizedBox(height: 6),
              Container(
                padding: const EdgeInsets.fromLTRB(12, 10, 12, 6),
                decoration: BoxDecoration(
                  color: const Color(0xFF222226),
                  borderRadius: BorderRadius.circular(14),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Text('你可能還想問',
                        style: TextStyle(color: Colors.white70, fontSize: 12, fontWeight: FontWeight.w700)),
                    for (final q in visibleFollowUps)
                      InkWell(
                        onTap: _loading ? null : () => _askSkill(_skillForQuestion(q), question: q),
                        child: Padding(
                          padding: const EdgeInsets.symmetric(vertical: 7),
                          child: Row(
                            children: [
                              Expanded(
                                child: Text(q, style: const TextStyle(color: Colors.white, fontSize: 12.5)),
                              ),
                              const Icon(Icons.chevron_right, color: Colors.white38, size: 16),
                            ],
                          ),
                        ),
                      ),
                    TextButton.icon(
                      onPressed: () => setState(() => _followUpBatch = (_followUpBatch + 1) % _followUpPools.length),
                      icon: const Icon(Icons.refresh, size: 16, color: Colors.white60),
                      label: const Text('換一批問題', style: TextStyle(color: Colors.white60, fontSize: 12)),
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 6),
              Row(
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  const Text(
                    '資料僅供研究參考，不構成買賣建議。',
                    style: TextStyle(color: Colors.white38, fontSize: 11),
                  ),
                  const SizedBox(width: 8),
                  IconButton(
                    visualDensity: VisualDensity.compact,
                    onPressed: () => setState(() => _feedbackUp = true),
                    icon: Icon(
                      Icons.thumb_up_outlined,
                      size: 16,
                      color: _feedbackUp == true ? _accentOrange : Colors.white38,
                    ),
                  ),
                  IconButton(
                    visualDensity: VisualDensity.compact,
                    onPressed: () => setState(() => _feedbackUp = false),
                    icon: Icon(
                      Icons.thumb_down_outlined,
                      size: 16,
                      color: _feedbackUp == false ? _accentOrange : Colors.white38,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 6),
              Row(
                children: [
                  Expanded(
                    child: TextField(
                      controller: _input,
                      style: const TextStyle(color: Colors.white, fontSize: 13.5),
                      onSubmitted: (val) {
                        final q = val.trim();
                        if (q.isEmpty) return;
                        _input.clear();
                        _askSkill('custom', question: q);
                      },
                      decoration: InputDecoration(
                        hintText: '輸入你想了解的個股問題…',
                        hintStyle: const TextStyle(color: Colors.white38, fontSize: 12.5),
                        filled: true,
                        fillColor: const Color(0xFF2A2A2E),
                        contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                        border: OutlineInputBorder(
                          borderRadius: BorderRadius.circular(22),
                          borderSide: BorderSide.none,
                        ),
                      ),
                    ),
                  ),
                  const SizedBox(width: 8),
                  IconButton.filled(
                    style: IconButton.styleFrom(backgroundColor: _accentOrange),
                    onPressed: _loading
                        ? null
                        : () {
                            final q = _input.text.trim();
                            if (q.isEmpty) return;
                            _input.clear();
                            _askSkill('custom', question: q);
                          },
                    icon: const Icon(Icons.arrow_upward, color: Colors.white),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}
