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

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.time.LocalDate;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * #411 抽取规则纯函数单测：边界样本=#376（research/date-structure-376-20261011）
 * 冻结夹具四形态+票面点名形态（发布与截止同日/跨月/仅年份/学年红线），全部用语料实证过的句式
 */
class ChunkDateFactsTest {

    @Test
    @DisplayName("发布与截止同日：两族各自独立抽取，互不替代")
    void publishAndDeadlineSameDay() {
        ChunkDateFacts.Dates dates = ChunkDateFacts.extract(
                "Annual Schedule 2026/27\nUpdated on 1 September 2026\n"
                        + "[Notification: 14 August 2026; Payment Deadline: 1 September 2026] "
                        + "Payment of Tuition Fee for Current Students (Semester One)");
        assertEquals(LocalDate.of(2026, 9, 1), dates.sourceDate());
        assertEquals(LocalDate.of(2026, 9, 1), dates.activityEndDate());
    }

    @Test
    @DisplayName("跨月：发布 7 月、截止 9 月，各自按自己的标记落值")
    void publishAndDeadlineCrossMonth() {
        ChunkDateFacts.Dates dates = ChunkDateFacts.extract(
                "Annual Schedule for Fee Payment for Academic Year 2026/27\n"
                        + "Updated on 21 July 2026\n"
                        + "[Notification: 14 August 2026; Payment Deadline: 1 September 2026] Payment of Tuition Fee");
        assertEquals(LocalDate.of(2026, 7, 21), dates.sourceDate());
        assertEquals(LocalDate.of(2026, 9, 1), dates.activityEndDate());
    }

    @Test
    @DisplayName("仅年份不成形：发布/截止都不落值（不虚构月日）")
    void yearOnlyYieldsNothing() {
        ChunkDateFacts.Dates dates = ChunkDateFacts.extract(
                "The arrangement applies to 2026. Deadline for submission will be announced in 2026.");
        assertNull(dates.sourceDate());
        assertNull(dates.activityEndDate());
    }

    @Test
    @DisplayName("#376 红线：学年形态 26/27、2026/27 拒判为日期；署期照常抽取")
    void academicYearFormsRejected() {
        // en-019nav 学年日历页形态：26/27 学年、无任何显式发布/截止标记 → 双 null（fixtures fx-unknown）
        ChunkDateFacts.Dates calendar = ChunkDateFacts.extract(
                "Academic calendar for the 26/27 academic year. Terms and teaching weeks are listed below.");
        assertTrue(calendar.isEmpty());

        // 学年紧邻真日期：2026/27 不得被当成日期，署期 21 July 2026 照常抽取
        ChunkDateFacts.Dates withUpdate = ChunkDateFacts.extract(
                "Annual Schedule for Academic Year 2026/27 Updated on 21 July 2026");
        assertEquals(LocalDate.of(2026, 7, 21), withUpdate.sourceDate());
        assertNull(withUpdate.activityEndDate());
    }

    @Test
    @DisplayName("en-022 语料形态：Registration was open until D → 截止族")
    void registrationOpenUntil() {
        ChunkDateFacts.Dates dates = ChunkDateFacts.extract(
                "Workshop 5 (7 October 2026). Registration was open until 28 August 2026.");
        assertEquals(LocalDate.of(2026, 8, 28), dates.activityEndDate());
        assertNull(dates.sourceDate());
    }

    @Test
    @DisplayName("中文形态：发布于/报名截止：前缀式与日期前置后缀式")
    void chineseMarkers() {
        assertEquals(LocalDate.of(2026, 10, 1),
                ChunkDateFacts.extract("图书馆开放时间调整\n发布于 2026年10月1日").sourceDate());
        assertEquals(LocalDate.of(2026, 10, 15),
                ChunkDateFacts.extract("工作坊报名须知：报名截止：2026年10月15日").activityEndDate());
        assertEquals(LocalDate.of(2026, 10, 15),
                ChunkDateFacts.extract("感兴趣的同学请于 2026年10月15日截止 前提交").activityEndDate());
    }

    @Test
    @DisplayName("美式月日年与月名缩写、ISO 署期均可解析")
    void americanAbbrevAndIsoForms() {
        assertEquals(LocalDate.of(2026, 7, 21),
                ChunkDateFacts.extract("Last updated: July 21, 2026").sourceDate());
        assertEquals(LocalDate.of(2026, 10, 2),
                ChunkDateFacts.extract("Last Reviewed on 2 Oct 2026").sourceDate());
        assertEquals(LocalDate.of(2026, 7, 21),
                ChunkDateFacts.extract("Updated: 2026-07-21").sourceDate());
    }

    @Test
    @DisplayName("显式报名句式：Register by / apply before / 截止标记")
    void explicitByBeforeDeadlines() {
        assertEquals(LocalDate.of(2026, 10, 15),
                ChunkDateFacts.extract("Register by 15 October 2026 to secure a seat.").activityEndDate());
        assertEquals(LocalDate.of(2026, 9, 30),
                ChunkDateFacts.extract("Students should apply before 30 September 2026.").activityEndDate());
    }

    @Test
    @DisplayName("无效历法（2 月 30 日）跳过，窗口内无有效日期则不产出")
    void invalidCalendarDateSkipped() {
        ChunkDateFacts.Dates dates = ChunkDateFacts.extract("Deadline: 30 February 2026");
        assertNull(dates.activityEndDate());
    }

    @Test
    @DisplayName("相对日期不换算：Apply by next Friday 不产出（不推算）")
    void relativeDateNotComputed() {
        ChunkDateFacts.Dates dates = ChunkDateFacts.extract("Apply by next Friday at noon.");
        assertNull(dates.activityEndDate());
    }

    @Test
    void explicitlyDatedActivityRangesUseTheirTerminalDay() {
        assertEquals(LocalDate.of(2026, 8, 30),
                ChunkDateFacts.extract("Subject Registration Period: 28 to 30 August 2026").activityEndDate());
        assertEquals(LocalDate.of(2026, 10, 6),
                ChunkDateFacts.extract("Application period: 4 August – 6 October 2026").activityEndDate());
        assertEquals(LocalDate.of(2026, 11, 21),
                ChunkDateFacts.extract("Exhibition: October 31–November 21, 2026").activityEndDate());
        assertEquals(LocalDate.of(2026, 9, 8),
                ChunkDateFacts.extract("Festival: 3-4 & 7-8 September 2026").activityEndDate());
        assertEquals(LocalDate.of(2026, 3, 18),
                ChunkDateFacts.extract("Workshop: 17 & 18 March 2026").activityEndDate());
        assertEquals(LocalDate.of(2026, 8, 14),
                ChunkDateFacts.extract("展览：2026年8月12日至14日").activityEndDate());
    }

    @Test
    void explicitDeadlineTakesPriorityWithinTheSameActivity() {
        assertEquals(LocalDate.of(2026, 9, 30),
                ChunkDateFacts.extract("Application Deadline:\n\n1 - 30 Sept 2026").activityEndDate());
        assertEquals(LocalDate.of(2026, 9, 23), ChunkDateFacts.extract("""
                ## The Workshop
                Date: 28 September 2026
                Registration deadline: 23 September 2026
                """).activityEndDate());
    }

    @Test
    void labelsUseOnlyTheirOwnField() {
        assertEquals(LocalDate.of(2027, 11, 13),
                ChunkDateFacts.extract("Robotics Workshop Date: 12 and 13 November 2027").activityEndDate());
        assertEquals(LocalDate.of(2027, 4, 7),
                ChunkDateFacts.extract("Dates: 6 & 7 April 2027 (Tuesday & Wednesday)").activityEndDate());
        assertNull(ChunkDateFacts.extract("Signature: __________ Date: \nUpdated on 12 June 2026").activityEndDate());
        assertNull(ChunkDateFacts.extract("Date: To be confirmed; updated 12 June 2026").activityEndDate());
        assertNull(ChunkDateFacts.extract("| Date: | Other field: 12 June 2026 |").activityEndDate());
        assertNull(ChunkDateFacts.extract("Date: 12 June 2026 or 13 June 2026").activityEndDate());
        assertNull(ChunkDateFacts.extract("Date: 12 June 2026/27").activityEndDate());
        assertNull(ChunkDateFacts.extract("Date: To be confirmed. Workshop B starts on 12 June 2026").activityEndDate());
        assertNull(ChunkDateFacts.extract("Deadline: To be confirmed. Workshop B starts on 12 June 2026").activityEndDate());
        assertNull(ChunkDateFacts.extract("Deadline: Updated on 12 June 2026").activityEndDate());
        assertNull(ChunkDateFacts.extract("Publication Date: 12 June 2026").activityEndDate());
        assertNull(ChunkDateFacts.extract("Issue Date: 12 June 2026").activityEndDate());
        assertNull(ChunkDateFacts.extract("Workshop A Date: 12 June 2026, Workshop B Deadline: 13 June 2026").activityEndDate());
    }

    @Test
    void dateLabelsAcceptAnExplicitClockFieldAndRoomCode() {
        LocalDate date = LocalDate.of(2026, 6, 12);
        assertEquals(date, ChunkDateFacts.extract(
                "Date: 12 June 2026 (Friday) Time: 2.30pm – 4.30pm Venue: B302").activityEndDate());
        assertEquals(date, ChunkDateFacts.extract(
                "Date: 12 June 2026 Time: 11:00 am - 12:00 noon").activityEndDate());
    }

    @Test
    void additionalScopeOrUnknownFieldsAfterATimeDoNotQualifyTheDate() {
        String prefix = "Date: 12 June 2026 (Friday) Time: 2.30pm – 4.30pm";
        for (String tail : List.of(
                " for returning applicants",
                " Venue: B302 for returning applicants",
                " Venue: B302 Eligibility: Returning applicants",
                "; Eligibility: Returning applicants")) {
            assertNull(ChunkDateFacts.extract(prefix + tail).activityEndDate(), tail);
        }
        assertNull(ChunkDateFacts.extract("Date: 12 June 2026 Time: 25:90 Venue: B302").activityEndDate());
        assertNull(ChunkDateFacts.extract("""
                Date: 12 June 2026 (Friday) Time: 2.30pm – 4.30pm Venue: B302
                For returning applicants only.
                """).activityEndDate());
    }

    @Test
    void datesInSeparateActivitiesCannotSetTheBlockDeadline() {
        assertNull(ChunkDateFacts.extract("""
                [Payment Deadline: 1 September 2026] Payment of Tuition Fee (Semester One)
                [Payment Deadline: 24 June 2027] Payment of Tuition Fee (Summer Term)
                """).activityEndDate());
        assertNull(ChunkDateFacts.extract("""
                ### Workshop A (Application period: 4 Aug - 6 Oct 2026)
                ### Workshop B - Deadline: 4 Sep 2026
                """).activityEndDate());
        assertNull(ChunkDateFacts.extract("""
                ## Events
                Event A Date: 12 June 2026
                Event B Date: 12 June 2026
                """).activityEndDate());
        assertNull(ChunkDateFacts.extract("""
                | Workshop A | 1 - 3 August 2026 |
                | Workshop B | 1 - 3 August 2026 |
                """).activityEndDate());
        assertNull(ChunkDateFacts.extract("""
                Date: To be confirmed
                Date: 12 June 2026
                """).activityEndDate());
    }

    @Test
    void datesAndPendingDeadlinesInSeparatePlainSectionsDoNotInheritTheFirstDeadline() {
        String first = "Visiting Seminar\nApplication deadline: 15 October 2026.\n\nVolunteer Induction\n";
        assertNull(ChunkDateFacts.extract(first + "The induction is scheduled for 31 October 2026.").activityEndDate());
        assertNull(ChunkDateFacts.extract(first + "Application deadline: to be announced.").activityEndDate());
        assertNull(ChunkDateFacts.extract(first.replace("\n\n", "\n")
                + "The induction is scheduled for 31 October 2026.").activityEndDate());
    }

    @Test
    void dateAndDeadlineFieldsOfTheSameActivityShareAnOwner() {
        LocalDate deadline = LocalDate.of(2026, 10, 15);
        assertEquals(deadline, ChunkDateFacts.extract("""
                Seminar
                Dates: 30–31 October 2026
                Application deadline: 15 October 2026
                """).activityEndDate());
        assertEquals(deadline, ChunkDateFacts.extract("""
                ## Seminar
                Date & Time: 31 October 2026 at 9 am
                Application deadline: 15 October 2026
                """).activityEndDate());
        assertEquals(deadline, ChunkDateFacts.extract("""
                | Seminar | Dates: 30–31 October 2026 | Application deadline: 15 October 2026 |
                """).activityEndDate());
        assertEquals(deadline, ChunkDateFacts.extract("""
                ## Seminar
                ### Registration
                Application deadline: 15 October 2026

                ### Access
                The venue has a ramp.
                """).activityEndDate());
    }

    @Test
    void anUnusableDeadlineFieldCannotBorrowAnEventDateOrAnotherActivityDeadline() {
        assertNull(ChunkDateFacts.extract("""
                ## Seminar
                Application deadline is yet to be confirmed, with the first class on 15 October 2026.
                """).activityEndDate());
        assertNull(ChunkDateFacts.extract("""
                ## Upcoming Activities
                ### Seminar
                Application deadline: 15 October 2026.
                ### Volunteer Induction
                Application deadline: check with the organizer.
                """).activityEndDate());
        assertNull(ChunkDateFacts.extract("""
                ## Upcoming Activities
                ### Seminar
                Application deadline: 15 October 2026.
                ### Volunteer Induction
                Applications open soon.
                """).activityEndDate());
    }

    @Test
    void fieldsAndExplicitSubjectRepeatTheSameActivityDeadline() {
        LocalDate deadline = LocalDate.of(2026, 10, 15);
        assertEquals(deadline, ChunkDateFacts.extract("""
                ## Seminar
                ### Application deadline
                15 October 2026
                ### Seminar schedule
                Dates: 30–31 October 2026.
                """).activityEndDate());
        assertEquals(deadline, ChunkDateFacts.extract("""
                ## Seminar
                Seminar application deadline: 15 October 2026.
                Seminar registration closes on 15 October 2026.
                """).activityEndDate());
    }

    @Test
    void undatedChildActivityDoesNotInheritTheParentDeadline() {
        assertNull(ChunkDateFacts.extract("""
                ## Seminar
                Application deadline: 15 October 2026.
                ### Volunteer Induction
                Applications open soon.
                """).activityEndDate());
    }

    @Test
    void aQualifiedDeadlineNeedsTheActivityAsItsSubject() {
        assertEquals(LocalDate.of(2026, 10, 15), ChunkDateFacts.extract("""
                ## Campus Workshop
                Application deadline for the Campus Workshop: 15 October 2026.
                """).activityEndDate());
        assertNull(ChunkDateFacts.extract("""
                ## Campus Workshop
                Application deadline for local students: 15 October 2026.
                """).activityEndDate());
    }

    @Test
    void deadlineScopeIsIndependentOfWhereTheQualifierAppears() {
        for (String field : List.of(
                "Application deadline for returning applicants is 15 October 2026.",
                "Application deadline is 15 October 2026 for returning applicants.",
                "For returning applicants, application deadline is 15 October 2026.",
                "Returning applicants' application deadline is 15 October 2026.",
                "Application deadline is 15 October 2026 (returning applicants only).",
                "Application deadline is 15 October 2026; for returning applicants.",
                "Application deadline is 15 October 2026.\nFor returning applicants only.",
                "For returning applicants only.\nApplication deadline is 15 October 2026.")) {
            assertNull(ChunkDateFacts.extract("## Campus Workshop\n" + field).activityEndDate(), field);
        }

        for (String field : List.of(
                "Application deadline for the Campus Workshop is 15 October 2026.",
                "Application deadline is 15 October 2026 for the Campus Workshop.",
                "For the Campus Workshop, application deadline is 15 October 2026.")) {
            assertEquals(LocalDate.of(2026, 10, 15),
                    ChunkDateFacts.extract("## Campus Workshop\n" + field).activityEndDate(), field);
        }
    }

    @Test
    void anotherUnresolvedDeadlinePreventsASingleBlockDeadline() {
        assertNull(ChunkDateFacts.extract("""
                ## Campus Workshop
                Application deadline is 15 October 2026.
                Registration deadline awaits confirmation.
                """).activityEndDate());
    }

    @Test
    void terminalYearMustBeExplicitlyPartOfTheDateExpression() {
        assertNull(ChunkDateFacts.extract("2026 Festival (1–3 September)").activityEndDate());
        assertNull(ChunkDateFacts.extract("| 2026 | September | 1–3 |").activityEndDate());
        assertNull(ChunkDateFacts.extract("Event: 1–3 September 2026/27").activityEndDate());
        assertNull(ChunkDateFacts.extract("Date: 30 and 31 February 2026").activityEndDate());
        assertNull(ChunkDateFacts.extract("Time: 11.30–15.00").activityEndDate());
        assertNull(ChunkDateFacts.extract("""
                Summer Camp A

                Summer Camp B takes place in June (6–18 June 2026).

                Summer Camp C
                """).activityEndDate());
        assertNull(ChunkDateFacts.extract("""
                ### Workshop A: 12–14 August 2026
                ### Workshop B: 1–3 September
                """).activityEndDate());
    }

    @Test
    @DisplayName("无标记语料：双 null（「日期未知」语义）；空白输入同样安全")
    void noMarkersYieldEmpty() {
        assertTrue(ChunkDateFacts.extract(
                "The Library offers workshops and orientation throughout the year. Visit the following pages.").isEmpty());
        assertTrue(ChunkDateFacts.extract(null).isEmpty());
        assertTrue(ChunkDateFacts.extract("   ").isEmpty());
    }

    @Test
    @DisplayName("toIsoDay：#275 口径 yyyy-MM-dd 序列化，null 直传")
    void isoDaySerialization() {
        assertEquals("2026-07-21", ChunkDateFacts.toIsoDay(LocalDate.of(2026, 7, 21)));
        assertNull(ChunkDateFacts.toIsoDay(null));
    }
}
