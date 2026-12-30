// 個股頁圖資 v2 擴充卡片（L338, L339, L341, L343, L344, L345, L346）。
// 僅呈現後端已發布的確定性或官方資料；缺值一律顯示「—」或「資料不足」，不補值、不推算。
import 'package:flutter/material.dart';

import 'final_visual_common.dart';

String _fmtFixed(Object? value, {int decimals = 2, String suffix = ''}) {
  final n = fvNumber(value);
  if (n == null || !n.isFinite) return '—';
  return '${n.toStringAsFixed(decimals)}$suffix';
}

String _fmtSigned(Object? value, {int decimals = 2, String suffix = ''}) {
  final n = fvNumber(value);
  if (n == null || !n.isFinite) return '—';
  final sign = n > 0 ? '+' : '';
  return '$sign${n.toStringAsFixed(decimals)}$suffix';
}

String _fmtLots(Object? shares) {
  final n = fvNumber(shares);
  if (n == null || !n.isFinite) return '—';
  return '${(n / 1000).toStringAsFixed(0)} 張';
}

Widget _kvChip(String label, String value, {Color? valueColor}) => Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
      decoration: BoxDecoration(
        color: fvCanvas,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: const Color(0xFFDCE6EA)),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(label, style: const TextStyle(color: fvMuted, fontSize: 11)),
          const SizedBox(height: 2),
          Text(
            value,
            style: TextStyle(
              color: valueColor ?? fvInk,
              fontSize: 13,
              fontWeight: FontWeight.w800,
            ),
          ),
        ],
      ),
    );

/// L344：MOPS 官方公司基本資料（股本、市值、掛牌年數、產業別）。
class FvCompanyProfileCard extends StatelessWidget {
  const FvCompanyProfileCard({
    required this.profile,
    this.latestClose,
    super.key,
  });

  final Map<String, dynamic> profile;
  final double? latestClose;

  @override
  Widget build(BuildContext context) {
    if (profile.isEmpty) {
      return fvBoundedState('公司基本資料尚未同步（將於下次盤後自動更新）');
    }
    final capitalTwd = fvNumber(profile['paid_in_capital_twd']);
    final capitalYi = capitalTwd != null && capitalTwd > 0
        ? '${(capitalTwd / 1e8).toStringAsFixed(2)} 億元'
        : '—';
    final issuedShares = fvNumber(profile['issued_shares']);
    final marketCapYi = (issuedShares != null &&
            issuedShares > 0 &&
            latestClose != null &&
            latestClose! > 0)
        ? '${(issuedShares * latestClose! / 1e8).toStringAsFixed(2)} 億元'
        : '—';
    final listingRaw = fvText(profile['listing_date'], missing: '');
    final listingDate = DateTime.tryParse(listingRaw);
    final yearsListed = listingDate == null
        ? '—'
        : '${((DateTime.now().difference(listingDate).inDays) / 365.25).clamp(0, 200).toStringAsFixed(1)} 年';
    final industry = fvText(profile['industry_name']);
    final market = fvText(profile['market']);
    final marketLabel = switch (market) {
      'TWSE' => '上市',
      'TPEX' => '上櫃',
      _ => market,
    };
    final foreignReg = fvText(profile['foreign_registration'], missing: '');
    final website = fvText(profile['website'], missing: '');
    final businessSummary = fvText(profile['business_summary'], missing: '');

    return fvPanel(
      child: Column(
        key: const Key('sdv2-company-profile-card'),
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            '公司基本資料',
            style: TextStyle(color: fvInk, fontWeight: FontWeight.w800, fontSize: 15),
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              _kvChip('市場', marketLabel),
              _kvChip('產業別', industry),
              _kvChip('實收資本額', capitalYi),
              _kvChip('預估市值', marketCapYi),
              _kvChip('掛牌年數', yearsListed),
              if (foreignReg.isNotEmpty) _kvChip('註冊地', foreignReg),
            ],
          ),
          if (businessSummary.isNotEmpty) ...[
            const SizedBox(height: 8),
            Text(
              '經營項目：$businessSummary',
              style: const TextStyle(color: fvInk, fontSize: 12),
            ),
          ],
          if (website.isNotEmpty) ...[
            const SizedBox(height: 4),
            Text(
              '網站：$website',
              style: const TextStyle(color: fvMuted, fontSize: 11),
            ),
          ],
          const SizedBox(height: 6),
          Text(
            '市值 = 最新收盤 × 發行普通股數。來源：TWSE/TPEx 官方基本資料（${fvText(profile['as_of_date'])}）。',
            style: const TextStyle(color: fvMuted, fontSize: 10),
          ),
        ],
      ),
    );
  }
}

/// L338：屬性評分 v1（短線價差／波段價值／長期存股）與短線特徵表。
class FvAttributesCard extends StatelessWidget {
  const FvAttributesCard({required this.attributes, super.key});

  final Map<String, dynamic> attributes;

  Widget _scoreBar(String label, Object? rawScore, Color color) {
    final score = fvNumber(rawScore);
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 2,
            alignment: WrapAlignment.spaceBetween,
            children: [
              Text(label, style: const TextStyle(color: fvInk, fontSize: 12, fontWeight: FontWeight.w700)),
              Text(
                score == null ? '資料不足' : '${score.toStringAsFixed(1)}%',
                style: TextStyle(color: score == null ? fvMuted : color, fontSize: 12, fontWeight: FontWeight.w800),
              ),
            ],
          ),
          const SizedBox(height: 4),
          ClipRRect(
            borderRadius: BorderRadius.circular(6),
            child: LinearProgressIndicator(
              value: score == null ? 0 : (score / 100).clamp(0.0, 1.0),
              minHeight: 8,
              backgroundColor: fvSoft,
              valueColor: AlwaysStoppedAnimation<Color>(score == null ? fvMuted : color),
            ),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    if (attributes.isEmpty) {
      return fvBoundedState('屬性評分尚未發布（將於下次盤後批次產出）');
    }
    final scores = fvMap(attributes['scores']);
    final feat = fvMap(attributes['short_term_features']);
    final cohort = fvText(attributes['cohort_size'], missing: '—');
    return fvPanel(
      child: Column(
        key: const Key('sdv2-attributes-card'),
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 4,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              const Text(
                '屬性評分（自有規則 v1）',
                style: TextStyle(color: fvInk, fontWeight: FontWeight.w800, fontSize: 15),
              ),
              Text(
                '樣本 $cohort 檔 · ${fvText(attributes['as_of_date'])}',
                style: const TextStyle(color: fvMuted, fontSize: 11),
              ),
            ],
          ),
          const SizedBox(height: 10),
          _scoreBar('短線價差', scores['short_term_score'], const Color(0xFFE65100)),
          _scoreBar('波段價值', scores['swing_value_score'], const Color(0xFF1565C0)),
          _scoreBar('長期存股', scores['dividend_score'], fvLoss),
          const SizedBox(height: 4),
          const Text(
            '短線特徵',
            style: TextStyle(color: fvInk, fontWeight: FontWeight.w700, fontSize: 12),
          ),
          const SizedBox(height: 6),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              _kvChip('20日均當沖', _fmtLots(feat['avg_day_trade_shares_20d'])),
              _kvChip('20日均量', _fmtLots(feat['avg_volume_shares_20d'])),
              _kvChip(
                '5日漲幅',
                _fmtSigned(feat['return_5d_pct'], suffix: '%'),
                valueColor: fvSignedColor(feat['return_5d_pct']),
              ),
              _kvChip('日振幅', _fmtFixed(feat['daily_amplitude_pct'], suffix: '%')),
              _kvChip(
                '量增減',
                _fmtSigned(feat['volume_change_5d_pct'], suffix: '%'),
                valueColor: fvSignedColor(feat['volume_change_5d_pct']),
              ),
            ],
          ),
          const SizedBox(height: 6),
          const Text(
            '全市場橫斷面百分位平均，僅供研究比較，不構成投資建議。',
            style: TextStyle(color: fvMuted, fontSize: 10),
          ),
        ],
      ),
    );
  }
}

/// L341：多空因素健診（規則表 v1）。
class FvBullBearCard extends StatelessWidget {
  const FvBullBearCard({required this.bullBear, super.key});

  final Map<String, dynamic> bullBear;

  @override
  Widget build(BuildContext context) {
    if (bullBear.isEmpty) {
      return fvBoundedState('多空因素健診尚未發布（將於下次盤後批次產出）');
    }
    final rules = fvRows(bullBear['rules']).map(fvMap).toList();
    final bullMatched = fvText(bullBear['bull_matched'], missing: '0');
    final bullEval = fvText(bullBear['bull_evaluated'], missing: '0');
    final bearMatched = fvText(bullBear['bear_matched'], missing: '0');
    final bearEval = fvText(bullBear['bear_evaluated'], missing: '0');

    return fvPanel(
      child: Column(
        key: const Key('sdv2-bull-bear-card'),
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            '多空因素健診',
            style: TextStyle(color: fvInk, fontWeight: FontWeight.w800, fontSize: 15),
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              _kvChip('多方符合', '$bullMatched / $bullEval 項', valueColor: fvGain),
              _kvChip('空方符合', '$bearMatched / $bearEval 項', valueColor: fvLoss),
            ],
          ),
          if (rules.isNotEmpty) ...[
            const SizedBox(height: 6),
            ExpansionTile(
              tilePadding: EdgeInsets.zero,
              title: const Text(
                '檢視規則明細與證據',
                style: TextStyle(color: fvInk, fontSize: 12, fontWeight: FontWeight.w700),
              ),
              children: [
                for (final r in rules)
                  Padding(
                    padding: const EdgeInsets.symmetric(vertical: 4),
                    child: Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Icon(
                          r['status'] == 'matched'
                              ? (r['side'] == 'bull' ? Icons.trending_up : Icons.trending_down)
                              : r['status'] == 'unavailable'
                                  ? Icons.help_outline
                                  : Icons.remove_circle_outline,
                          size: 16,
                          color: r['status'] == 'matched'
                              ? (r['side'] == 'bull' ? fvGain : fvLoss)
                              : fvMuted,
                        ),
                        const SizedBox(width: 6),
                        Expanded(
                          child: Text(
                            '${fvText(r['label'])}'
                            '${r['evidence'] != null ? '（${fvText(r['evidence'])}）' : r['status'] == 'unavailable' ? '（資料不足）' : ''}',
                            style: TextStyle(
                              color: r['status'] == 'matched' ? fvInk : fvMuted,
                              fontSize: 12,
                              fontWeight: r['status'] == 'matched' ? FontWeight.w700 : FontWeight.w400,
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
              ],
            ),
          ],
          Text(
            '規則版本：${fvText(bullBear['rule_version'])} · 日期：${fvText(bullBear['as_of_date'])}',
            style: const TextStyle(color: fvMuted, fontSize: 10),
          ),
        ],
      ),
    );
  }
}

/// L339：同業本益比（產業 PE 中位數）。
class FvPeerPeCard extends StatelessWidget {
  const FvPeerPeCard({required this.peerPe, super.key});

  final Map<String, dynamic> peerPe;

  @override
  Widget build(BuildContext context) {
    if (peerPe.isEmpty) {
      return fvBoundedState('同業本益比尚未發布（將於下次盤後批次產出）');
    }
    final status = fvText(peerPe['status'], missing: 'insufficient_peers');
    final industry = fvText(peerPe['industry_name']);
    final count = fvText(peerPe['peer_count'], missing: '0');
    return fvPanel(
      child: Column(
        key: const Key('sdv2-peer-pe-card'),
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '同業本益比 · $industry',
            style: const TextStyle(color: fvInk, fontWeight: FontWeight.w800, fontSize: 15),
          ),
          const SizedBox(height: 8),
          if (status == 'available')
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                _kvChip('本股 PE', _fmtFixed(peerPe['symbol_pe'], decimals: 1, suffix: ' 倍')),
                _kvChip('同業中位數', _fmtFixed(peerPe['peer_pe_median'], decimals: 1, suffix: ' 倍')),
                _kvChip(
                  '相對同業',
                  _fmtSigned(peerPe['relative_to_peer_pct'], decimals: 1, suffix: '%'),
                  valueColor: fvSignedColor(peerPe['relative_to_peer_pct']),
                ),
                _kvChip(
                  'P25–P75',
                  '${_fmtFixed(peerPe['peer_pe_p25'], decimals: 1)}–${_fmtFixed(peerPe['peer_pe_p75'], decimals: 1)}',
                ),
              ],
            )
          else
            Text(
              '同產業有效本益比樣本不足（$count 檔，至少需 3 檔），不計算中位數。',
              style: const TextStyle(color: fvMuted, fontSize: 12),
            ),
          const SizedBox(height: 6),
          Text(
            '排除 PE ≤ 0 或 ≥ 500 極端值 · 同業有效樣本 $count 檔 · ${fvText(peerPe['as_of_date'])}',
            style: const TextStyle(color: fvMuted, fontSize: 10),
          ),
        ],
      ),
    );
  }
}

/// L346：財報比率（收益比、本業佔比、ROE、ROA、負債比）。
class FvFinancialRatiosCard extends StatelessWidget {
  const FvFinancialRatiosCard({required this.ratios, super.key});

  final Map<String, dynamic> ratios;

  @override
  Widget build(BuildContext context) {
    final quarters = fvRows(ratios['quarters']).map(fvMap).toList().reversed.toList();
    if (quarters.isEmpty) {
      return fvBoundedState('收益比／本業佔比／ROE／ROA 尚未同步');
    }
    return fvPanel(
      child: Column(
        key: const Key('sdv2-financial-ratios-card'),
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            '財報獲利與結構比率（累季口徑）',
            style: TextStyle(color: fvInk, fontWeight: FontWeight.w800, fontSize: 15),
          ),
          const SizedBox(height: 8),
          LayoutBuilder(
            builder: (context, constraints) => SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: ConstrainedBox(
                constraints: BoxConstraints(minWidth: constraints.maxWidth),
                child: Table(
                  defaultColumnWidth: const IntrinsicColumnWidth(),
                  children: [
                    TableRow(
                      decoration: const BoxDecoration(color: Color(0xFF6F7C86)),
                      children: [
                        for (final h in const ['季度', '收益比', '本業佔比', 'ROE(累)', 'ROE(年化)', 'ROA(累)', '負債比'])
                          Padding(
                            padding: const EdgeInsets.symmetric(vertical: 7, horizontal: 6),
                            child: Text(
                              h,
                              textAlign: TextAlign.center,
                              style: const TextStyle(color: Colors.white, fontSize: 11, fontWeight: FontWeight.w700),
                            ),
                          ),
                      ],
                    ),
                    for (var i = 0; i < quarters.length; i++)
                      TableRow(
                        decoration: BoxDecoration(color: fvDatedRowColor(i)),
                        children: [
                          for (final v in [
                            fvText(quarters[i]['period']),
                            _fmtFixed(quarters[i]['profit_margin_pct'], decimals: 1, suffix: '%'),
                            _fmtFixed(quarters[i]['core_business_ratio_pct'], decimals: 1, suffix: '%'),
                            _fmtFixed(quarters[i]['roe_ytd_pct'], decimals: 1, suffix: '%'),
                            _fmtFixed(quarters[i]['roe_annualized_pct'], decimals: 1, suffix: '%'),
                            _fmtFixed(quarters[i]['roa_ytd_pct'], decimals: 1, suffix: '%'),
                            _fmtFixed(quarters[i]['debt_ratio_pct'], decimals: 1, suffix: '%'),
                          ])
                            Padding(
                              padding: const EdgeInsets.symmetric(vertical: 7, horizontal: 6),
                              child: Text(
                                v,
                                textAlign: TextAlign.right,
                                style: const TextStyle(color: fvInk, fontSize: 12),
                              ),
                            ),
                        ],
                      ),
                  ],
                ),
              ),
            ),
          ),
          const SizedBox(height: 6),
          Text(
            '${fvText(ratios['as_of_date'], missing: '').isNotEmpty ? '基準日 ${fvText(ratios['as_of_date'])} · ' : ''}${fvText(ratios['basis_note'], missing: '來源：TWSE/TPEx 官方 OpenAPI 損益與資產負債表')}',
            style: const TextStyle(color: fvMuted, fontSize: 10),
          ),
        ],
      ),
    );
  }
}

/// L343：TDCC 集保股權分散表（大戶持股、偷偷賣股、籌碼分佈）。
class FvTdccChipsCard extends StatelessWidget {
  const FvTdccChipsCard({required this.tdcc, super.key});

  final Map<String, dynamic> tdcc;

  @override
  Widget build(BuildContext context) {
    if (tdcc.isEmpty) {
      return fvBoundedState('TDCC 集保股權分散資料尚未同步');
    }
    final buckets = fvRows(tdcc['buckets']).map(fvMap).toList();
    final stealth = fvMap(tdcc['stealth_selling']);
    final stealthDetected = stealth['detected'] == true;
    final stealthStatus = fvText(stealth['status'], missing: 'insufficient_history');

    return fvPanel(
      child: Column(
        key: const Key('sdv2-tdcc-chips-card'),
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 6,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              const Text(
                '集保股權分散（TDCC）',
                style: TextStyle(color: fvInk, fontWeight: FontWeight.w800, fontSize: 15),
              ),
              if (stealthDetected)
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                  decoration: BoxDecoration(
                    color: fvLimitDownFill,
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(color: fvLoss),
                  ),
                  child: const Text(
                    '偵測大戶調節／散戶接手',
                    style: TextStyle(color: fvLoss, fontSize: 11, fontWeight: FontWeight.w800),
                  ),
                ),
            ],
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              _kvChip(
                '400張以上',
                '${_fmtFixed(tdcc['major_400_pct'], decimals: 2, suffix: '%')}'
                '${tdcc['major_400_delta_pct'] != null ? ' (${_fmtSigned(tdcc['major_400_delta_pct'], suffix: '%')})' : ''}',
              ),
              _kvChip(
                '1000張以上',
                '${_fmtFixed(tdcc['major_1000_pct'], decimals: 2, suffix: '%')}'
                '${tdcc['major_1000_delta_pct'] != null ? ' (${_fmtSigned(tdcc['major_1000_delta_pct'], suffix: '%')})' : ''}',
              ),
              _kvChip(
                '10張以下(散戶)',
                '${_fmtFixed(tdcc['retail_10_pct'], decimals: 2, suffix: '%')}'
                '${tdcc['retail_10_delta_pct'] != null ? ' (${_fmtSigned(tdcc['retail_10_delta_pct'], suffix: '%')})' : ''}',
              ),
              _kvChip('總股東人數', fvText(tdcc['total_holders'])),
            ],
          ),
          if (buckets.isNotEmpty) ...[
            const SizedBox(height: 10),
            for (final b in buckets)
              Padding(
                padding: const EdgeInsets.only(bottom: 6),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            fvText(b['label']),
                            style: const TextStyle(color: fvInk, fontSize: 11),
                          ),
                        ),
                        Text(
                          _fmtFixed(b['pct'], decimals: 2, suffix: '%'),
                          style: const TextStyle(color: fvInk, fontSize: 11, fontWeight: FontWeight.w700),
                        ),
                      ],
                    ),
                    const SizedBox(height: 2),
                    LinearProgressIndicator(
                      value: ((fvNumber(b['pct']) ?? 0) / 100).clamp(0.0, 1.0),
                      minHeight: 7,
                      backgroundColor: fvSoft,
                      valueColor: AlwaysStoppedAnimation<Color>(
                        const {'400_1000', 'gt_1000'}.contains(b['key']) ? fvGain : fvTeal,
                      ),
                    ),
                  ],
                ),
              ),
          ],
          const SizedBox(height: 4),
          Text(
            '資料日：${fvText(tdcc['data_date'])}'
            '${stealthStatus == 'insufficient_history' ? ' · 累積滿 2 週後啟用偷偷賣股規則判斷' : ''}',
            style: const TextStyle(color: fvMuted, fontSize: 10),
          ),
        ],
      ),
    );
  }
}

/// L345：法說會行事曆（TWSE/TPEx 第12款重大訊息累積）。
class FvInvestorConferenceCard extends StatelessWidget {
  const FvInvestorConferenceCard({
    required this.conferences,
    this.compact = false,
    super.key,
  });

  final Map<String, dynamic> conferences;
  final bool compact;

  int? _daysUntil(String? isoDate) {
    if (isoDate == null || isoDate.isEmpty) return null;
    final parsed = DateTime.tryParse(isoDate);
    if (parsed == null) return null;
    final taipeiNow = DateTime.now().toUtc().add(const Duration(hours: 8));
    final today = DateTime(taipeiNow.year, taipeiNow.month, taipeiNow.day);
    final target = DateTime(parsed.year, parsed.month, parsed.day);
    return target.difference(today).inDays;
  }

  @override
  Widget build(BuildContext context) {
    final events = fvRows(conferences['events']).map(fvMap).toList();
    final nextConf = fvMap(conferences['next_conference']);
    final nextDate = fvText(nextConf['conference_date'], missing: '');
    final days = _daysUntil(nextDate);

    if (compact) {
      if (nextConf.isEmpty || days == null || days < 0) return const SizedBox.shrink();
      return fvPanel(
        tone: FvCardTone.sky,
        child: Wrap(
          key: const Key('sdv2-conference-banner'),
          spacing: 8,
          runSpacing: 4,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            const Icon(Icons.event_available_outlined, color: fvTeal, size: 18),
            Text(
              days == 0 ? '今日召開法說會' : '法說會 $days 天後',
              style: const TextStyle(color: fvTeal, fontWeight: FontWeight.w800, fontSize: 13),
            ),
            Text(
              '$nextDate${nextConf['conference_time'] != null ? ' ${fvText(nextConf['conference_time'])}' : ''}',
              style: const TextStyle(color: fvInk, fontSize: 12),
            ),
          ],
        ),
      );
    }

    if (events.isEmpty) {
      return fvBoundedState('近期尚無第12款法人說明會公告');
    }

    return fvPanel(
      child: Column(
        key: const Key('sdv2-conference-card'),
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 4,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              const Text(
                '法人說明會行事曆',
                style: TextStyle(color: fvInk, fontWeight: FontWeight.w800, fontSize: 15),
              ),
              if (days != null && days >= 0)
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                  decoration: BoxDecoration(
                    color: fvSoft,
                    borderRadius: BorderRadius.circular(10),
                  ),
                  child: Text(
                    days == 0 ? '今日' : '$days 天後',
                    style: const TextStyle(color: fvTeal, fontSize: 11, fontWeight: FontWeight.w800),
                  ),
                ),
            ],
          ),
          const SizedBox(height: 8),
          for (final ev in events.reversed.take(6))
            Padding(
              padding: const EdgeInsets.only(bottom: 7),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    '${fvText(ev['conference_date'])}${ev['conference_time'] != null ? ' · ${fvText(ev['conference_time'])}' : ''}',
                    style: const TextStyle(color: fvInk, fontSize: 12, fontWeight: FontWeight.w700),
                  ),
                  Text(
                    fvText(ev['subject']),
                    style: const TextStyle(color: fvInk, fontSize: 12),
                  ),
                  if (ev['location'] != null)
                    Text(
                      '地點：${fvText(ev['location'])}',
                      style: const TextStyle(color: fvMuted, fontSize: 11),
                    ),
                ],
              ),
            ),
          Text(
            fvText(conferences['source_note'], missing: '來源：TWSE/TPEx 第12款重大訊息'),
            style: const TextStyle(color: fvMuted, fontSize: 10),
          ),
        ],
      ),
    );
  }
}
