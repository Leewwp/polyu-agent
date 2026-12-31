/*
 * Licensed to the Apache Software Foundation (ASF) under one or more
 * contributor license agreements.  See the NOTICE file distributed with
 * this work for additional information regarding copyright ownership.
 * The ASF licenses this file to You under the Apache License, Version 2.0
 * (the "License"); you may not use this file except in compliance with
 * the License.  You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

package com.nageoffer.ai.ragent.core.chunk.dates;

import java.time.DateTimeException;
import java.time.LocalDate;
import java.time.Month;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 抽取块文本中独立的资料发布日期与活动终日。
 * 活动日期须属于同一活动，截止标记优先于日期标签与区间终日。
 */
public final class ChunkDateFacts {

    /**
     * 抽取结果：两个日期各自独立可空，双 null = 本块无日期事实（「日期未知」语义）
     */
    public record Dates(LocalDate sourceDate, LocalDate activityEndDate) {

        public static final Dates EMPTY = new Dates(null, null);

        public boolean isEmpty() {
            return sourceDate == null && activityEndDate == null;
        }
    }

    private static final DateTimeFormatter ISO_DAY = DateTimeFormatter.ISO_LOCAL_DATE;

    /** 月名 token：全称在前、缩写在后（Sept 先于 Sep），后邻字母即拒判（防 Mayday 之类粘连） */
    private static final String MONTHS =
            "January|February|March|April|May|June|July|August|September|October|November|December"
                    + "|Sept|Sep|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Oct|Nov|Dec";

    /**
     * 日期文法（完整日期=日+月+年三要素齐备，缺一即不成形）：
     * 英式日-月-年 / 美式月-日-年 / 中式年月日 / ISO 短横线 / ISO 斜杠；
     * 数字侧加不咬边界守卫（防从更长数字串中部起配）；学年形态只含年+一份两位数，天然不满足文法
     */
    private static final Pattern FULL_DATE = Pattern.compile(
            "(?i)(?:(?<!\\d)(\\d{1,2})\\s+(" + MONTHS + ")\\.?(?![A-Za-z])\\s+(\\d{4})(?!\\d))"
                    + "|(?:(" + MONTHS + ")\\.?(?![A-Za-z])\\s+(?<!\\d)(\\d{1,2})(?!\\d)\\s*,?\\s+(\\d{4})(?!\\d))"
                    + "|(?:(\\d{4})年(\\d{1,2})月(\\d{1,2})日?)"
                    + "|(?:(?<!\\d)(\\d{4})-(\\d{1,2})-(\\d{1,2})(?!\\d))"
                    + "|(?:(?<!\\d)(\\d{4})/(\\d{1,2})/(\\d{1,2})(?!\\d))");

    private static final Map<String, Integer> MONTH_INDEX = buildMonthIndex();

    /**
     * 发布标记：页面发布/更新署期。白名单保守——泛指时间（如 during 2026）不触发
     */
    private static final List<Pattern> SOURCE_MARKERS = List.of(
            Pattern.compile("(?i)\\b(?:last\\s+|page\\s+)?updated(?:\\s+on)?\\b"),
            Pattern.compile("(?i)\\bpublished?\\s+on\\b"),
            Pattern.compile("(?i)\\bpublication\\s+date\\b"),
            Pattern.compile("(?i)\\blast\\s+revised(?:\\s+on)?\\b"),
            Pattern.compile("(?i)\\blast\\s+reviewed(?:\\s+on)?\\b"),
            Pattern.compile("(?i)\\bdate\\s+of\\s+issue\\b"),
            Pattern.compile("(?i)\\bissue\\s+date\\b"),
            Pattern.compile("发布于|发布日期|更新于|更新日期|最后更新|最新更新|刊登日期"));

    /**
     * 截止标记：报名/申请/缴费等显式截止句式；en-022 语料形态（Registration was open until …）单列
     */
    private static final List<Pattern> DEADLINE_MARKERS = List.of(
            Pattern.compile("(?i)\\b(?:(?:registration|application|payment|submission)\\h+)?deadline\\b"),
            Pattern.compile("(?i)\\bclosing\\s+date\\b"),
            Pattern.compile("(?i)\\b(?:register|registration|apply|application|enrol|enrolment|enroll|enrollment|submit|submission|payment|pay)\\s+(?:by|before)\\b"),
            Pattern.compile("(?i)\\bopen\\s+until\\b"),
            Pattern.compile("(?i)\\b(?:registration|enrolment|enrollment|application)\\s+(?:was\\s+)?(?:open\\s+)?until\\b"),
            Pattern.compile("(?i)\\bclos(?:e|es|ed|ing)\\s+on\\b"),
            Pattern.compile("(?:报名|申请|登记|缴费|递交)?截止(?:日期|时间)?"));

    /** 中文后缀式截止：日期在前、标记在后（{@code 2026年10月15日截止}），仅归属截止族 */
    private static final Pattern SUFFIX_DEADLINE = Pattern.compile("(\\d{4})年(\\d{1,2})月(\\d{1,2})日?\\s*截止");

    /** 标记到日期的搜索窗口：超出视为日期不属于该标记（防跨句误配） */
    private static final int MARKER_DATE_WINDOW = 60;

    private static final String DAY = "\\d{1,2}";
    private static final String MONTH = "(?:" + MONTHS + ")\\.?(?![A-Za-z])";
    private static final String YEAR = "\\d{4}(?![\\d/])";
    private static final String DASH = "[–—\\-−~～－]";
    private static final String INTERVAL_SEPARATOR = "\\h*(?:" + DASH + "|\\bto\\b)\\h*";
    private static final String DAY_BOUNDARY = "(?<![\\p{L}\\d:/.])";
    private static final String FIRST_DAY = "(?<first>" + DAY + ")";
    private static final String FIRST_MONTH = "(?<firstMonth>" + MONTH + ")";
    private static final String FIRST_YEAR = "(?<firstYear>" + YEAR + ")";
    private static final String LAST_DAY = "(?<last>" + DAY + ")";
    private static final String LAST_MONTH = "(?<month>" + MONTH + ")";
    private static final String LAST_YEAR = "(?<year>" + YEAR + ")";
    private static final String DAY_LIST_SEPARATOR = "\\h*(?:&|\\band\\b)\\h*";

    private static final List<Pattern> ENGLISH_INTERVALS = List.of(
            Pattern.compile("(?i)" + DAY_BOUNDARY + FIRST_DAY
                    + "(?:\\h+" + FIRST_MONTH + "(?:\\h+" + FIRST_YEAR + ")?"
                    + "(?:\\h*\\(\\d{1,2}:\\d{2}(?:am|pm)?\\))?)?"
                    + INTERVAL_SEPARATOR
                    + "(?:(?<firstEnd>" + DAY + ")" + DAY_LIST_SEPARATOR
                    + "(?<lastStart>" + DAY + ")" + INTERVAL_SEPARATOR + ")?"
                    + LAST_DAY + "\\h+" + LAST_MONTH + "\\h*,?\\h+" + LAST_YEAR),
            Pattern.compile("(?i)(?<![\\p{L}])" + FIRST_MONTH + "\\h+" + FIRST_DAY
                    + "(?:,?\\h+" + FIRST_YEAR + ")?" + INTERVAL_SEPARATOR
                    + "(?:" + LAST_MONTH + "\\h+)?" + LAST_DAY + ",?\\h+" + LAST_YEAR));
    private static final Pattern ENGLISH_DAY_LIST = Pattern.compile("(?i)" + DAY_BOUNDARY + FIRST_DAY
            + DAY_LIST_SEPARATOR + LAST_DAY + "\\h+" + LAST_MONTH + "\\h*,?\\h+" + LAST_YEAR);
    private static final Pattern CHINESE_INTERVAL = Pattern.compile("(?<!\\d)" + LAST_YEAR + "年"
            + "(?<month>" + DAY + ")月\\h*" + FIRST_DAY + "日?\\h*(?:" + DASH + "|至|到)\\h*"
            + "(?:(?<firstEnd>" + DAY + ")日?\\h*[及和与、,，&]\\h*"
            + "(?<lastStart>" + DAY + ")日?\\h*(?:" + DASH + "|至|到)\\h*)?" + LAST_DAY + "日(?!\\d)");
    private static final Pattern YEARLESS_INTERVAL = Pattern.compile("(?i)" + DAY_BOUNDARY
            + DAY + "(?:\\h+" + MONTH + ")?" + INTERVAL_SEPARATOR + DAY + "\\h+" + MONTH
            + "|(?<![\\d年])" + DAY + "月\\h*" + DAY + "日?\\h*(?:" + DASH + "|至|到)\\h*" + DAY + "日");
    private static final Pattern DEADLINE_COPULA = Pattern.compile(
            "(?i)^(?:(?:of|for|in)\\h+[^.!?。！？:：]{1,48}\\h+)?is\\b\\h*");
    private static final Pattern DATE_VALUE_PREFIX = Pattern.compile(
            "(?i)^(?:[:：]\\h*)?(?:(?:on|by|before)\\h+)?"
                    + "(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\\h+)?"
                    + "(?:\\d{1,2}(?::\\d{2})?\\h*(?:am|pm)(?:\\h+[A-Z]{2,4})?\\h+on\\h+)?");
    private static final Pattern FIELD_SECTION = Pattern.compile(
            "(?i)(?:dates?(?:\\h*&\\h*time)?|schedule|(?:application|registration|enrol[lm]ent|enrollment|"
                    + "payment|submission)(?:\\h+deadline)?|deadline|closing\\h+date|截止(?:日期|时间)?|报名截止(?:日期|时间)?)");
    private static final Pattern INFORMATION_SECTION = Pattern.compile(
            "(?i)access(?:ibility)?(?:\\h+(?:information|details))?");
    private static final Pattern CHINESE_DEADLINE_FIELD = Pattern.compile(
            "(?:(?:报名|申请|登记|缴费|递交)截止(?:日期|时间)?|截止(?:日期|时间))");
    private static final Pattern DEADLINE_SCOPE = Pattern.compile(
            "(?i)^for\\h+(?:the\\h+)?(?<scope>[^.!?。！？:：]{1,60}?)(?:\\h*[:：]\\h*|\\h+is\\h+)");
    private static final Pattern ACADEMIC_YEAR_SCOPE = Pattern.compile("(?i)\\d{4}/\\d{2}(?:\\h+academic\\h+year)?");
    private static final Pattern PREPOSED_SCOPE = Pattern.compile("(?i)^for\\h+(.+?)\\h*[,.:：—–-]$");
    private static final Pattern POSTPOSED_SCOPE = Pattern.compile("(?i)^for\\h+(.+?)\\h*[.!?。！？]?$");
    private static final String WEEKDAY = "Mon(?:day)?|Tue(?:sday)?|Wed(?:nesday)?|Thu(?:rsday)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?";
    private static final Pattern WEEKDAY_NOTE = Pattern.compile(
            "(?i)^\\h*\\((?:" + WEEKDAY + ")(?:\\h*(?:&|and)\\h*(?:" + WEEKDAY + "))?\\)");
    private static final String CLOCK_TIME = "(?:(?:0?[1-9]|1[0-2])(?:[:.][0-5]\\d)?\\h*[ap]\\.?m\\.?"
            + "|(?:12[:.]00\\h+)?(?:noon|midnight)|(?:[01]?\\d|2[0-3])[:.][0-5]\\d)";
    private static final Pattern DATE_TIME_FIELDS = Pattern.compile(
            "(?i)Time\\h*[:：]\\h*" + CLOCK_TIME + "(?:" + INTERVAL_SEPARATOR + CLOCK_TIME + ")?"
                    + "(?:\\h+Venue\\h*[:：]\\h*(?:[A-Z][A-Z0-9-]*)?\\d[A-Z0-9-]*)?");
    private static final Pattern PROSE_DEADLINE_PREFIX = Pattern.compile(
            "(?i)(?:the(?:\\h+clearance)?|students\\h+should|"
                    + "(?:read\\h+more\\h+)?(?:apply|register)\\h+now\\h*\\(|"
                    + ".*\\ball\\h+\\p{L}+\\h+users\\h+should\\h+take\\h+note\\h+that\\h+the|"
                    + "\\[|工作坊报名须知[:：])");
    private static final Pattern DATE_PURPOSE = Pattern.compile(
            "(?i)to\\h+(?:secure|reserve)\\h+(?:a|your)\\h+(?:seat|place)[.!?]?");
    private static final Pattern FIELD_CLOSURE = Pattern.compile("^[\\h.。!！?？)）\\]]*$");
    private static final Pattern SCOPE_CUE = Pattern.compile(
            "(?i)^(?:for\\b|(?:only|exclusively)\\b|(?:(?:this|it|the deadline)\\h+)?(?:applies|applicable|available)\\b)"
                    + "|\\b(?:only|exclusively)\\h+(?:for|to|applies?)\\b|\\b(?:only|exclusively)[.!?。！？]?$");
    private static final Pattern SEPARATE_DEADLINE = Pattern.compile("(?i)\\b(?:separate|different|own|another)$");
    private static final Pattern DEADLINE_RELATION = Pattern.compile("(?i)(?:by|before|until|on)$");
    private static final Pattern SENTENCE_BOUNDARY = Pattern.compile(
            "(?<![\\p{L}]\\.[\\p{L}]\\.)(?<=[.!?。！？])\\h+(?=\\p{L})");
    private static final Pattern DATE_LABEL = Pattern.compile("(?i)\\bdates?(?<time>\\h*&\\h*time)?\\h*[:：]");
    private static final Pattern MARKDOWN_HEADING = Pattern.compile("^\\h*(#{1,6})\\h+");
    private static final Pattern FIELD_SEPARATOR = Pattern.compile("(?i)\\h*[|;；]\\h*|</t[dh]>\\h*<t[dh]\\b[^>]*>");
    private static final Pattern HTML_FIELD_EDGE = Pattern.compile("(?i)^(?:<[^>]+>)+|(?:<[^>]+>)+$");
    private static final Pattern TABLE_ROW_END = Pattern.compile("(?i)</tr\\s*>");

    private enum ActivityDateKind {
        DEADLINE, LABEL, INTERVAL, DATE_MENTION
    }

    private record Candidate(ActivityDateKind kind, LocalDate date, int line, int owner, boolean explicitSubject) {
    }

    private record Heading(int line, int level, String title, Heading parent, boolean attached) {
        Heading activity() {
            return attached ? parent.activity() : this;
        }
    }

    private record DateMatch(LocalDate date, int start, int end) {
    }

    private record LabelMatch(ActivityDateKind kind, int start, int end) {
    }

    public record ActivityDate(LocalDate endDate, boolean ambiguous, boolean unresolved) {
        private static final ActivityDate UNKNOWN = new ActivityDate(null, false, false);
        private static final ActivityDate UNRESOLVED = new ActivityDate(null, false, true);
        private static final ActivityDate AMBIGUOUS = new ActivityDate(null, true, false);

        public boolean conflictsWith(LocalDate storedEndDate) {
            return ambiguous || storedEndDate != null && (unresolved || endDate != null && !storedEndDate.equals(endDate));
        }
    }

    private ChunkDateFacts() {
    }

    /**
     * 从块文本抽取两个独立日期事实；content 为 null/空白返回 {@link Dates#EMPTY}
     */
    public static Dates extract(String content) {
        if (content == null || content.isBlank()) {
            return Dates.EMPTY;
        }
        LocalDate source = earliestMarkedDate(content, SOURCE_MARKERS);
        return new Dates(source, activityDate(content).endDate());
    }

    public static ActivityDate activityDate(String content) {
        if (content == null || content.isBlank()) {
            return ActivityDate.UNKNOWN;
        }

        String[] lines = TABLE_ROW_END.matcher(content).replaceAll("$0\n").split("\\R");
        List<Candidate> candidates = new ArrayList<>();
        Map<Integer, Heading> headings = new HashMap<>();
        Heading heading = null;
        int firstLine = nextNonblankLine(lines, 0);
        int paragraph = firstLine;
        boolean ordinaryDate = false;

        for (int line = firstLine; line < lines.length; line++) {
            if (lines[line].isBlank()) {
                paragraph = line + 1;
                continue;
            }
            Matcher headingMatch = MARKDOWN_HEADING.matcher(lines[line]);
            boolean isHeading = headingMatch.find();
            String text = isHeading ? lines[line].substring(headingMatch.end()).strip() : lines[line].strip();
            if (isHeading) {
                int level = headingMatch.group(1).length();
                Heading parent = heading;
                while (parent != null && parent.level() >= level) {
                    parent = parent.parent();
                }
                heading = new Heading(line, level, text, parent, parent != null && isAttachedSection(text, parent.activity()));
                headings.put(line, heading);
            }

            if (heading == null && line > paragraph && !candidates.isEmpty() && line + 1 < lines.length
                    && looksLikePlainTitle(lines[line]) && startsDateDetails(lines[line + 1])) {
                paragraph = line;
            }
            Heading activity = heading == null ? null : heading.activity();
            String[] fields = FIELD_SEPARATOR.split(text);
            boolean row = text.startsWith("|") || text.toLowerCase(Locale.ROOT).contains("<tr");
            boolean unboundSiblingField = fields.length > 1 && Arrays.stream(fields).map(String::strip)
                    .anyMatch(field -> hasUnboundScope(field, activity) && activityLabels(field).isEmpty());
            int owner = row ? line : activity == null ? paragraph : activity.line();
            boolean scopedDate = row || activity != null || line > paragraph && looksLikePlainTitle(lines[paragraph]);
            for (String field : fields) {
                String value = HTML_FIELD_EDGE.matcher(field.strip()).replaceAll("").strip();
                List<LabelMatch> labels = activityLabels(value);
                List<DateMatch> intervals = intervalMatches(value);
                int sourceMarker = firstSourceMarker(value);
                int fromField = candidates.size();
                int consumedThrough = line;
                for (int index = 0; index < labels.size(); index++) {
                    LabelMatch label = labels.get(index);
                    int bound = index + 1 < labels.size() ? labels.get(index + 1).start() : value.length();
                    String after = value.substring(label.end(), bound);
                    after = after.substring(0, firstSourceMarker(after)).strip();
                    String before = value.substring(0, label.start()).strip();
                    String marker = value.substring(label.start(), label.end());
                    LocalDate date = null;
                    boolean isField = label.kind() != ActivityDateKind.DEADLINE;
                    if (label.kind() == ActivityDateKind.DEADLINE) {
                        Matcher copula = DEADLINE_COPULA.matcher(after);
                        boolean hasCopula = copula.find();
                        boolean delimited = after.startsWith(":") || after.startsWith("：");
                        Matcher scope = DEADLINE_SCOPE.matcher(after);
                        boolean qualified = scope.find();
                        boolean chineseField = before.isEmpty() && CHINESE_DEADLINE_FIELD.matcher(marker).matches();
                        boolean declared = delimited || hasCopula || qualified || chineseField
                                || before.isEmpty() && !marker.equalsIgnoreCase("deadline")
                                || PREPOSED_SCOPE.matcher(before).matches() || SEPARATE_DEADLINE.matcher(before).find()
                                || DEADLINE_RELATION.matcher(marker).find();
                        boolean standalone = !row && fields.length == 1 && before.isEmpty() && isStandaloneDeadline(after);
                        date = suffixDeadline(value.substring(0, label.end()));
                        if (date != null && !acceptsValueTail(after, activity) && !after.matches("前(?:提交|报名|申请|登记|递交)[。.]?")) {
                            date = null;
                        } else if (date == null && acceptsDeadlinePrefix(before, activity)) {
                            if (qualified) {
                                String subject = scope.group("scope").strip();
                                if (isSupportedScope(subject, activity)) {
                                    date = parseActivityValue(after.substring(scope.end()), activity);
                                }
                            } else {
                                date = parseActivityValue(hasCopula ? after.substring(copula.end()) : after, activity);
                            }
                        }
                        if (date == null && standalone) {
                            int nextLine = nextNonblankLine(lines, line + 1);
                            date = nextLine < lines.length ? standaloneDeadlineDate(lines[nextLine].strip()) : null;
                            if (date != null) {
                                consumedThrough = nextLine;
                            }
                        }
                        isField = declared || standalone || date != null;
                    } else if (label.kind() == ActivityDateKind.LABEL) {
                        date = parseActivityValue(after, activity, fields.length == 1);
                    }
                    if (isField) {
                        Matcher scope = PREPOSED_SCOPE.matcher(before);
                        boolean explicitSubject = activity != null && (namesActivity(before, activity)
                                || scope.matches() && isSupportedScope(scope.group(1), activity));
                        int labelOwner = row || isHeading || before.isEmpty() || explicitSubject ? owner : line;
                        boolean unboundScope = date != null && (unboundSiblingField
                                || hasAdjacentUnboundScope(lines, line, consumedThrough, activity));
                        candidates.add(new Candidate(label.kind(), unboundScope ? null : date, line, labelOwner, explicitSubject));
                    }
                }

                for (DateMatch interval : intervals) {
                    if (interval.start() < sourceMarker && (labels.isEmpty() || interval.start() < labels.get(0).start())) {
                        boolean located = (row || heading != null || line == firstLine)
                                && findActivityDate(value, value.length()) != null;
                        candidates.add(new Candidate(ActivityDateKind.INTERVAL,
                                located ? interval.date() : null, line, owner, false));
                    }
                }
                Matcher yearless = YEARLESS_INTERVAL.matcher(value);
                while (yearless.find()) {
                    int start = yearless.start();
                    if (intervals.stream().noneMatch(interval -> interval.start() <= start && start < interval.end())
                            && start < sourceMarker && (labels.isEmpty() || start < labels.get(0).start())) {
                        candidates.add(new Candidate(ActivityDateKind.INTERVAL, null, line, owner, false));
                        break;
                    }
                }
                if (candidates.size() - fromField > 1) {
                    return ActivityDate.AMBIGUOUS;
                }
                line = consumedThrough;
                if (candidates.size() == fromField && containsCompleteDate(value, sourceMarker)) {
                    ordinaryDate = true;
                    if (scopedDate) {
                        candidates.add(new Candidate(ActivityDateKind.DATE_MENTION, null, line, owner, false));
                    }
                }
            }
        }

        if (candidates.isEmpty()) {
            // An old cutoff can have come from a complete date on a different line or field.
            return ordinaryDate || !headings.isEmpty() || earliestMarkedDate(content, DEADLINE_MARKERS) != null
                    ? ActivityDate.UNRESOLVED : ActivityDate.UNKNOWN;
        }
        Candidate first = candidates.get(0);
        if (hasOtherHeading(headings, first)
                || candidates.stream().anyMatch(candidate -> candidate.owner() != first.owner())) {
            return ActivityDate.AMBIGUOUS;
        }

        LocalDate selected = null;
        for (ActivityDateKind kind : ActivityDateKind.values()) {
            List<Candidate> family = candidates.stream().filter(candidate -> candidate.kind() == kind).toList();
            if (family.isEmpty()) {
                continue;
            }
            if (kind == ActivityDateKind.DATE_MENTION) {
                break;
            }
            Candidate preferred = family.get(0);
            if (family.stream().skip(1).anyMatch(candidate -> !sameObservation(headings, preferred, candidate))) {
                return ActivityDate.AMBIGUOUS;
            }
            if (selected == null) {
                if (preferred.date() == null) {
                    return ActivityDate.UNRESOLVED;
                }
                selected = preferred.date();
            }
        }
        return selected == null ? ActivityDate.UNRESOLVED : new ActivityDate(selected, false, false);
    }

    private static boolean startsDateDetails(String line) {
        return containsCompleteDate(line, firstSourceMarker(line)) || !activityLabels(line).isEmpty();
    }

    private static boolean looksLikePlainTitle(String line) {
        String text = line.strip();
        return !text.isEmpty() && !text.startsWith("-")
                && ".!?。！？".indexOf(text.charAt(text.length() - 1)) < 0
                && !containsCompleteDate(text, text.length());
    }

    private static boolean containsCompleteDate(String text, int limit) {
        Matcher date = FULL_DATE.matcher(text);
        while (date.find() && date.end() <= limit) {
            if (toLocalDate(date) != null) {
                return true;
            }
        }
        return false;
    }

    private static boolean hasOtherHeading(Map<Integer, Heading> headings, Candidate candidate) {
        Heading activity = headings.get(candidate.owner());
        if (activity == null) {
            activity = headings.values().stream()
                    .filter(heading -> heading.line() <= candidate.line())
                    .max(Comparator.comparingInt(Heading::line))
                    .map(Heading::activity)
                    .orElse(null);
        }
        for (Heading heading : headings.values()) {
            if (!heading.attached()) {
                Heading ancestor = activity;
                while (ancestor != null && ancestor != heading) {
                    ancestor = ancestor.parent();
                }
                if (ancestor == null) {
                    return true;
                }
            }
        }
        return false;
    }

    private static boolean sameObservation(Map<Integer, Heading> headings, Candidate first, Candidate other) {
        return first.date() != null && first.date().equals(other.date()) && headings.containsKey(first.owner())
                && (first.explicitSubject() && other.explicitSubject()
                    || (first.line() == first.owner() || other.line() == other.owner()) && first.line() != other.line());
    }

    private static boolean isAttachedSection(String text, Heading activity) {
        String title = text.split("[:：]", 2)[0].strip();
        String subject = activity.title();
        String role = subjectPrefix(title, subject) ? title.substring(subject.length()).strip() : title;
        return FIELD_SECTION.matcher(role).matches() || INFORMATION_SECTION.matcher(role).matches();
    }

    private static boolean namesActivity(String text, Heading activity) {
        String title = activity.title();
        return text.equalsIgnoreCase(title)
                || subjectPrefix(text, title) && FIELD_SECTION.matcher(text.substring(title.length()).strip()).matches();
    }

    private static boolean subjectPrefix(String text, String subject) {
        return text.length() > subject.length()
                && text.regionMatches(true, 0, subject, 0, subject.length())
                && Character.isWhitespace(text.charAt(subject.length()));
    }

    private static boolean isStandaloneDeadline(String after) {
        return after.isEmpty() || after.equals(":") || after.equals("：");
    }

    private static LocalDate parseActivityValue(String value, Heading activity) {
        return parseActivityValue(value, activity, false);
    }

    private static LocalDate parseActivityValue(String value, Heading activity, boolean allowTimeField) {
        String dateText = DATE_VALUE_PREFIX.matcher(value).replaceFirst("").strip();
        DateMatch match = findActivityDate(dateText, MARKER_DATE_WINDOW);
        if (match == null || match.start() != 0) {
            return null;
        }
        String tail = dateText.substring(match.end());
        boolean timed = allowTimeField && DATE_TIME_FIELDS.matcher(WEEKDAY_NOTE.matcher(tail).replaceFirst("").strip()).matches();
        return timed || acceptsValueTail(tail, activity) ? match.date() : null;
    }

    private static boolean acceptsDeadlinePrefix(String before, Heading activity) {
        if (before.isEmpty() || activity != null && namesActivity(before, activity)) {
            return true;
        }
        Matcher scope = PREPOSED_SCOPE.matcher(before);
        if (scope.matches()) {
            return isSupportedScope(scope.group(1), activity);
        }
        Matcher boundary = SENTENCE_BOUNDARY.matcher(before);
        int start = 0;
        while (boundary.find()) {
            start = boundary.end();
        }
        String currentClause = before.substring(start).strip();
        return currentClause.endsWith(".") && !SCOPE_CUE.matcher(currentClause).find()
                || PROSE_DEADLINE_PREFIX.matcher(currentClause).matches();
    }

    private static boolean acceptsValueTail(String suffix, Heading activity) {
        String tail = WEEKDAY_NOTE.matcher(suffix).replaceFirst("").strip();
        if (FIELD_CLOSURE.matcher(tail).matches() || DATE_PURPOSE.matcher(tail).matches()) {
            return true;
        }
        if (tail.startsWith("]") || tail.startsWith(".") || tail.startsWith("。")) {
            String following = tail.substring(1).strip();
            return !hasUnboundScope(following, activity);
        }
        Matcher scope = POSTPOSED_SCOPE.matcher(tail);
        return scope.matches() && isSupportedScope(scope.group(1), activity);
    }

    private static boolean hasAdjacentUnboundScope(String[] lines, int first, int last, Heading activity) {
        int previous = first - 1;
        int next = nextNonblankLine(lines, last + 1);
        while (previous >= 0 && lines[previous].isBlank()) {
            previous--;
        }
        return previous >= 0 && standaloneScope(lines[previous], activity)
                || next < lines.length && standaloneScope(lines[next], activity);
    }

    private static boolean standaloneScope(String text, Heading activity) {
        return hasUnboundScope(text.strip(), activity) && activityLabels(text).isEmpty();
    }

    private static boolean hasUnboundScope(String value, Heading activity) {
        if (!SCOPE_CUE.matcher(value).find()) {
            return false;
        }
        Matcher scope = POSTPOSED_SCOPE.matcher(value);
        return !scope.matches() || !isSupportedScope(scope.group(1), activity);
    }

    private static boolean isSupportedScope(String subject, Heading activity) {
        String scope = subject.strip().replaceFirst("(?i)^the\\h+", "");
        return activity != null && scope.equalsIgnoreCase(activity.title())
                || ACADEMIC_YEAR_SCOPE.matcher(scope).matches();
    }

    private static int nextNonblankLine(String[] lines, int next) {
        while (next < lines.length && lines[next].isBlank()) {
            next++;
        }
        return next;
    }

    private static LocalDate standaloneDeadlineDate(String value) {
        if (value.endsWith(".") || value.endsWith("。")) {
            value = value.substring(0, value.length() - 1);
        }
        List<DateMatch> intervals = intervalMatches(value);
        if (intervals.size() == 1 && intervals.get(0).start() == 0 && intervals.get(0).end() == value.length()) {
            return intervals.get(0).date();
        }
        Matcher fullDate = FULL_DATE.matcher(value);
        return fullDate.matches() ? toLocalDate(fullDate) : null;
    }

    private static List<LabelMatch> activityLabels(String field) {
        List<LabelMatch> labels = new ArrayList<>();
        Matcher dateLabel = DATE_LABEL.matcher(field);
        while (dateLabel.find()) {
            final int labelStart = dateLabel.start();
            boolean sourceLabel = SOURCE_MARKERS.stream().anyMatch(pattern ->
                    pattern.matcher(field).results().anyMatch(match -> match.start() <= labelStart && match.end() > labelStart));
            if (!sourceLabel) {
                ActivityDateKind kind = dateLabel.group("time") == null
                        ? ActivityDateKind.LABEL : ActivityDateKind.DATE_MENTION;
                labels.add(new LabelMatch(kind, dateLabel.start(), dateLabel.end()));
            }
        }
        for (Pattern pattern : DEADLINE_MARKERS) {
            Matcher deadline = pattern.matcher(field);
            while (deadline.find()) {
                labels.add(new LabelMatch(ActivityDateKind.DEADLINE, deadline.start(), deadline.end()));
            }
        }
        labels.sort(Comparator.comparingInt(LabelMatch::start).thenComparing(Comparator.comparingInt(LabelMatch::end).reversed()));
        List<LabelMatch> distinct = new ArrayList<>();
        for (LabelMatch label : labels) {
            if (distinct.isEmpty() || label.start() >= distinct.get(distinct.size() - 1).end()) {
                distinct.add(label);
            }
        }
        return distinct;
    }

    private static int firstSourceMarker(String value) {
        int end = value.length();
        for (Pattern marker : SOURCE_MARKERS) {
            Matcher match = marker.matcher(value);
            if (match.find()) {
                end = Math.min(end, match.start());
            }
        }
        return end;
    }

    private static DateMatch findActivityDate(String value, int limit) {
        Matcher boundary = SENTENCE_BOUNDARY.matcher(value);
        int bound = boundary.find() ? Math.min(limit, boundary.start()) : limit;
        List<DateMatch> intervals = intervalMatches(value).stream()
                .filter(match -> match.end() <= bound)
                .toList();
        if (intervals.size() > 1) {
            return null;
        }
        DateMatch match = intervals.isEmpty() ? null : intervals.get(0);
        Matcher dates = FULL_DATE.matcher(value);
        while (dates.find() && dates.end() <= bound) {
            if (match != null && dates.start() >= match.start() && dates.end() <= match.end()) {
                continue;
            }
            LocalDate parsed = toLocalDate(dates);
            if (parsed == null || dates.end() < value.length() && value.charAt(dates.end()) == '/') {
                continue;
            }
            if (match != null) {
                return null;
            }
            match = new DateMatch(parsed, dates.start(), dates.end());
        }
        return match;
    }

    private static List<DateMatch> intervalMatches(String value) {
        List<DateMatch> matches = new ArrayList<>();
        for (Pattern pattern : ENGLISH_INTERVALS) {
            Matcher matcher = pattern.matcher(value);
            while (matcher.find()) {
                boolean multiSegment = pattern == ENGLISH_INTERVALS.get(0);
                String lastMonth = matcher.group("month");
                if (lastMonth == null) {
                    lastMonth = matcher.group("firstMonth");
                }
                String firstMonth = matcher.group("firstMonth");
                int month = monthOf(lastMonth.replace(".", ""));
                int startMonth = firstMonth == null ? month : monthOf(firstMonth.replace(".", ""));
                LocalDate date = intervalEnd(matcher, startMonth, month, false, multiSegment);
                matches.add(new DateMatch(date, matcher.start(), matcher.end()));
            }
        }
        Matcher chinese = CHINESE_INTERVAL.matcher(value);
        while (chinese.find()) {
            int month = Integer.parseInt(chinese.group("month"));
            matches.add(new DateMatch(intervalEnd(chinese, month, month, true, true), chinese.start(), chinese.end()));
        }
        Matcher pair = ENGLISH_DAY_LIST.matcher(value);
        while (pair.find()) {
            int month = monthOf(pair.group("month").replace(".", ""));
            matches.add(new DateMatch(intervalEnd(pair, month, month, true, false), pair.start(), pair.end()));
        }
        return matches;
    }

    private static LocalDate intervalEnd(Matcher matcher, int startMonth, int endMonth,
                                         boolean sharedYear, boolean multiSegment) {
        int year = Integer.parseInt(matcher.group("year"));
        int first = Integer.parseInt(matcher.group("first"));
        int last = Integer.parseInt(matcher.group("last"));
        try {
            LocalDate end = LocalDate.of(year, endMonth, last);
            String firstYear = sharedYear ? matcher.group("year") : matcher.group("firstYear");
            boolean reversed = firstYear == null
                    ? first < 1 || first > Month.of(startMonth).maxLength() || startMonth == endMonth && first > last
                    : LocalDate.of(Integer.parseInt(firstYear), startMonth, first).isAfter(end);
            if (multiSegment && matcher.group("firstEnd") != null) {
                int firstEnd = Integer.parseInt(matcher.group("firstEnd"));
                int lastStart = Integer.parseInt(matcher.group("lastStart"));
                reversed |= firstEnd < first || firstEnd >= lastStart || lastStart > last;
            }
            return reversed ? null : end;
        } catch (DateTimeException invalid) {
            return null;
        }
    }

    /**
     * 扫全部标记族的全部命中：命中处窗口内能取到有效日期者参与竞选，取标记位置最早的一处
     */
    private static LocalDate earliestMarkedDate(String content, List<Pattern> markers) {
        LocalDate best = null;
        int bestPos = Integer.MAX_VALUE;
        for (Pattern marker : markers) {
            Matcher m = marker.matcher(content);
            while (m.find()) {
                if (m.start() >= bestPos) {
                    break;
                }
                LocalDate date = firstDateAfter(content, m.end());
                if (date != null) {
                    best = date;
                    bestPos = m.start();
                    break;
                }
                // 本命中窗口内无完整日期：继续看该标记更晚的命中
            }
        }
        return best;
    }

    /**
     * 从 from 起在窗口内找首个历法有效的完整日期；学年形态不满足文法，天然拒判
     */
    private static LocalDate firstDateAfter(String content, int from) {
        int windowEnd = Math.min(content.length(), from + MARKER_DATE_WINDOW);
        Matcher m = FULL_DATE.matcher(content);
        if (from > windowEnd) {
            return null;
        }
        m.region(from, windowEnd);
        while (m.find()) {
            LocalDate parsed = toLocalDate(m);
            if (parsed != null) {
                return parsed;
            }
        }
        return null;
    }

    private static LocalDate suffixDeadline(String content) {
        Matcher suffix = SUFFIX_DEADLINE.matcher(content);
        while (suffix.find()) {
            if (suffix.end() == content.length()) {
                try {
                    return LocalDate.of(Integer.parseInt(suffix.group(1)), Integer.parseInt(suffix.group(2)),
                            Integer.parseInt(suffix.group(3)));
                } catch (DateTimeException invalid) {
                    return null;
                }
            }
        }
        return null;
    }

    /** 按文法分支还原日期；无效历法（如 2 月 30 日）返回 null 由调用方继续找下一匹配 */
    private static LocalDate toLocalDate(Matcher m) {
        try {
            if (m.group(1) != null) {
                return LocalDate.of(Integer.parseInt(m.group(3)), monthOf(m.group(2)), Integer.parseInt(m.group(1)));
            }
            if (m.group(4) != null) {
                return LocalDate.of(Integer.parseInt(m.group(6)), monthOf(m.group(4)), Integer.parseInt(m.group(5)));
            }
            if (m.group(7) != null) {
                return LocalDate.of(Integer.parseInt(m.group(7)), Integer.parseInt(m.group(8)),
                        Integer.parseInt(m.group(9)));
            }
            if (m.group(10) != null) {
                return LocalDate.of(Integer.parseInt(m.group(10)), Integer.parseInt(m.group(11)),
                        Integer.parseInt(m.group(12)));
            }
            if (m.group(13) != null) {
                return LocalDate.of(Integer.parseInt(m.group(13)), Integer.parseInt(m.group(14)),
                        Integer.parseInt(m.group(15)));
            }
        } catch (Exception ignored) {
            // 越界日期（2 月 30 日等）按无效丢弃，继续找下一个匹配
        }
        return null;
    }

    private static int monthOf(String token) {
        return MONTH_INDEX.get(token.toLowerCase(Locale.ROOT));
    }

    private static Map<String, Integer> buildMonthIndex() {
        String[] full = {"january", "february", "march", "april", "may", "june",
                "july", "august", "september", "october", "november", "december"};
        String[] abbrev = {"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sept", "sep",
                "oct", "nov", "dec"};
        int[] abbrevMonth = {1, 2, 3, 4, 5, 6, 7, 8, 9, 9, 10, 11, 12};
        Map<String, Integer> index = new HashMap<>();
        for (int i = 0; i < full.length; i++) {
            index.put(full[i], i + 1);
        }
        for (int i = 0; i < abbrev.length; i++) {
            index.putIfAbsent(abbrev[i], abbrevMonth[i]);
        }
        return Map.copyOf(index);
    }

    /** yyyy-MM-dd 序列化（#275 口径，向量 metadata 与读回通道的统一格式） */
    public static String toIsoDay(LocalDate date) {
        return date == null ? null : date.format(ISO_DAY);
    }
}
