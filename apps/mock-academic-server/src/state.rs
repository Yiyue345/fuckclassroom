use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine as _};
use chrono::{Duration, Local};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::{Arc, RwLock};

pub const MOCK_STUDENT_ID: i64 = 224039;
pub const MOCK_STUDENT_CODE: &str = "2200310101";
pub const MOCK_STUDENT_NAME: &str = "模拟测试学生";
pub const MOCK_LAB_ACCESS_TOKEN: &str = "mock-lab-access-token-224039";

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct MockConfig {
    pub latency_ms: u64,
    pub force_auth_expired: bool,
    pub predicate_pending_polls: u32,
}

impl Default for MockConfig {
    fn default() -> Self {
        Self {
            latency_ms: 0,
            force_auth_expired: false,
            predicate_pending_polls: 0,
        }
    }
}

#[derive(Clone, Debug)]
pub struct SelectionTurn {
    pub id: i64,
    pub name: String,
    pub allow_enter: bool,
    pub start_offset_hours: i64,
    pub end_offset_hours: i64,
    pub semester_id: i64,
    pub semester_name: String,
}

impl SelectionTurn {
    pub fn start_str(&self) -> String {
        (Local::now() + Duration::hours(self.start_offset_hours))
            .format("%Y-%m-%d %H:%M:%S")
            .to_string()
    }

    pub fn end_str(&self) -> String {
        (Local::now() + Duration::hours(self.end_offset_hours))
            .format("%Y-%m-%d %H:%M:%S")
            .to_string()
    }

    pub fn is_currently_open(&self) -> bool {
        if !self.allow_enter {
            return false;
        }
        let now = Local::now();
        let start = now + Duration::hours(self.start_offset_hours);
        let end = now + Duration::hours(self.end_offset_hours);
        // start_offset_hours <= 0 < end_offset_hours means currently open
        start <= now && now < end
    }
}

#[derive(Clone, Debug)]
pub struct Department {
    pub id: i64,
    pub code: String,
    pub name: String,
}

#[derive(Clone, Debug)]
pub struct Teacher {
    pub id: i64,
    pub code: String,
    pub name: String,
    pub department_id: i64,
    pub department_name: String,
}

#[derive(Clone, Debug)]
pub struct MockLesson {
    pub id: i64,
    pub semester_id: i64,
    pub code: String,
    pub name_zh: String,
    pub course_id: i64,
    pub course_code: String,
    pub course_name: String,
    pub credits: f64,
    pub teachers: Vec<(i64, String)>,
    pub department_id: i64,
    pub department_name: String,
    pub campus_id: i64,
    pub campus_name: String,
    pub course_type_id: i64,
    pub course_type_name: String,
    pub course_property_id: i64,
    pub course_property_name: String,
    pub exam_mode_id: i64,
    pub exam_mode_name: String,
    pub teach_lang: String,
    pub compulsory: String,
    pub grade: i64,
    pub week_start: i64,
    pub week_end: i64,
    pub weekdays: Vec<i64>,
    pub periods: Vec<i64>,
    pub room: String,
    pub schedule_text: String,
    pub limit_count: i64,
    pub std_count: i64,
    pub total_periods: i64,
    pub remark: String,
    pub in_major_plan: bool,
    pub in_retake: bool,
    pub in_selection_turn: bool,
    pub conflict_slot_key: Option<String>,
    pub predicate_confirm_code: Option<String>,
}

impl MockLesson {
    pub fn to_selection_json(&self) -> Value {
        let teachers_json: Vec<Value> = self
            .teachers
            .iter()
            .map(|(id, name)| json!({ "id": id, "nameZh": name, "nameEn": name }))
            .collect();
        let group_id = self.id * 10 + 1;
        json!({
            "id": self.id,
            "code": self.code,
            "nameZh": self.name_zh,
            "limitCount": self.limit_count,
            "coursePackAssoc": Value::Null,
            "scheduleGroupAssoc": group_id,
            "scheduleGroups": [
                {
                    "id": group_id,
                    "default": true,
                    "limitCount": self.limit_count,
                    "dateTimePlace": { "textZh": self.schedule_text }
                }
            ],
            "course": {
                "id": self.course_id,
                "code": self.course_code,
                "nameZh": self.course_name,
                "credits": self.credits
            },
            "teachers": teachers_json,
            "campus": { "id": self.campus_id, "nameZh": self.campus_name },
            "courseType": { "id": self.course_type_id, "nameZh": self.course_type_name },
            "courseProperty": { "id": self.course_property_id, "nameZh": self.course_property_name },
            "openDepartment": { "id": self.department_id, "nameZh": self.department_name },
            "dateTimePlace": { "textZh": self.schedule_text }
        })
    }

    pub fn to_catalog_json(&self) -> Value {
        let assignments: Vec<Value> = self
            .teachers
            .iter()
            .map(|(id, name)| json!({ "teacher": { "id": id }, "person": { "nameZh": name } }))
            .collect();
        json!({
            "id": self.id,
            "code": self.code,
            "nameZh": self.name_zh,
            "course": {
                "id": self.course_id,
                "code": self.course_code,
                "nameZh": self.course_name,
                "credits": self.credits
            },
            "openDepartment": { "id": self.department_id, "nameZh": self.department_name },
            "courseType": { "id": self.course_type_id, "nameZh": self.course_type_name },
            "courseProperty": { "id": self.course_property_id, "nameZh": self.course_property_name },
            "examMode": { "id": self.exam_mode_id, "nameZh": self.exam_mode_name },
            "campus": { "id": self.campus_id, "nameZh": self.campus_name },
            "teachLang": { "nameZh": self.teach_lang },
            "teacherAssignmentList": assignments,
            "scheduleText": {
                "dateTimePlaceText": { "textZh": self.schedule_text }
            },
            "stdCount": self.std_count,
            "limitCount": self.limit_count,
            "requiredPeriodInfo": { "total": self.total_periods },
            "remark": self.remark
        })
    }
}

#[derive(Clone, Debug)]
pub struct AsyncOperation {
    pub remaining_pending: u32,
    pub response_data: Value,
}

#[derive(Clone, Debug)]
pub struct LabSemester {
    pub value: String,
    pub text: String,
}

#[derive(Clone, Debug)]
pub struct LabCourse {
    pub id: String,
    pub semester: String,
    pub course_name: String,
    pub course_code: String,
    pub task_name: String,
    pub teacher_name: String,
    pub class_name: String,
    pub grade_name: String,
    pub mode: LabCourseMode,
}

#[derive(Clone, Debug)]
pub enum LabCourseMode {
    Groups(Vec<LabGroup>),
    Subjects(Vec<LabSubjectCategory>),
}

#[derive(Clone, Debug)]
pub struct LabGroup {
    pub id: String,
    pub name: String,
    pub begin_offset_hours: i64,
    pub end_offset_hours: i64,
    pub has_select: bool,
    pub select_count: i64,
    pub max_count: i64,
    pub items: Vec<(String, String)>,
}

impl LabGroup {
    pub fn begin_iso(&self) -> String {
        (Local::now() + Duration::hours(self.begin_offset_hours))
            .format("%Y-%m-%dT%H:%M:%S+08:00")
            .to_string()
    }

    pub fn end_iso(&self) -> String {
        (Local::now() + Duration::hours(self.end_offset_hours))
            .format("%Y-%m-%dT%H:%M:%S+08:00")
            .to_string()
    }

    pub fn to_json(&self) -> Value {
        let item_list: Vec<Value> = self
            .items
            .iter()
            .map(|(subject_name, time)| {
                json!({
                    "subjectName": subject_name,
                    "name": subject_name,
                    "time": time,
                    "schedule": time
                })
            })
            .collect();
        json!({
            "groupInfo": {
                "id": self.id,
                "name": self.name,
                "groupName": self.name,
                "selectBeginTime": self.begin_iso(),
                "selectEndTime": self.end_iso()
            },
            "hasSelect": self.has_select,
            "selectCount": self.select_count,
            "maxCount": self.max_count,
            "itemList": item_list
        })
    }
}

#[derive(Clone, Debug)]
pub struct LabSubjectCategory {
    pub category_type: String,
    pub need_complete: i64,
    pub subjects: Vec<LabSubject>,
}

impl LabSubjectCategory {
    pub fn selected_count(&self) -> i64 {
        self.subjects
            .iter()
            .filter(|subject| !subject.selected_item_string.is_empty())
            .count() as i64
    }

    pub fn to_json(&self) -> Value {
        let list: Vec<Value> = self
            .subjects
            .iter()
            .map(|subject| {
                json!({
                    "id": subject.id,
                    "name": subject.name,
                    "subjectName": subject.name,
                    "stuId": MOCK_STUDENT_ID.to_string(),
                    "selectItemString": subject.selected_item_string
                })
            })
            .collect();
        json!({
            "type": self.category_type,
            "needComplete": self.need_complete,
            "selectCount": self.selected_count(),
            "list": list
        })
    }
}

#[derive(Clone, Debug)]
pub struct LabSubject {
    pub id: String,
    pub name: String,
    pub selected_item_string: String,
    pub selected_slot_item_ids: Option<String>,
    pub slots: Vec<LabSlot>,
}

#[derive(Clone, Debug)]
pub struct LabSlot {
    pub slot_id: String,
    pub entries: Vec<LabSlotEntry>,
    pub is_full: bool,
    pub is_ending: bool,
    pub not_begin: bool,
    pub is_conflict: bool,
    pub is_theory_conflict: bool,
}

impl LabSlot {
    pub fn item_ids(&self) -> String {
        self.entries
            .iter()
            .map(|entry| entry.id.as_str())
            .collect::<Vec<_>>()
            .join(",")
    }

    pub fn summary_string(&self) -> String {
        self.entries
            .iter()
            .map(|entry| {
                format!(
                    "第{}周 {} {}~{}节 {}",
                    entry.week_num,
                    entry.week_and_date,
                    entry.lesson_begin,
                    entry.lesson_end,
                    entry.room_name
                )
            })
            .collect::<Vec<_>>()
            .join("；")
    }

    pub fn to_json(&self) -> Value {
        let list: Vec<Value> = self
            .entries
            .iter()
            .map(|entry| {
                json!({
                    "id": entry.id,
                    "weekNum": entry.week_num,
                    "weekAndDate": entry.week_and_date,
                    "lessonBegin": entry.lesson_begin,
                    "lessonEnd": entry.lesson_end,
                    "tecName": entry.tec_name,
                    "roomName": entry.room_name
                })
            })
            .collect();
        json!({
            "list": list,
            "isFull": self.is_full,
            "isEnding": self.is_ending,
            "notBegin": self.not_begin,
            "isConflict": self.is_conflict,
            "isTheoryConflict": self.is_theory_conflict
        })
    }
}

#[derive(Clone, Debug)]
pub struct LabSlotEntry {
    pub id: String,
    pub week_num: i64,
    pub week_and_date: String,
    pub lesson_begin: i64,
    pub lesson_end: i64,
    pub tec_name: String,
    pub room_name: String,
}

#[derive(Clone, Debug)]
pub struct MockWorld {
    pub config: MockConfig,
    pub departments: Vec<Department>,
    pub teachers: Vec<Teacher>,
    pub turns: Vec<SelectionTurn>,
    pub lessons: BTreeMap<i64, MockLesson>,
    pub selected_by_turn: HashMap<i64, HashSet<i64>>,
    pub next_op_id: u64,
    pub predicate_ops: HashMap<String, AsyncOperation>,
    pub action_ops: HashMap<String, AsyncOperation>,
    pub lab_semesters: Vec<LabSemester>,
    pub lab_courses: Vec<LabCourse>,
}

pub type SharedState = Arc<RwLock<MockWorld>>;

pub fn create_shared_state() -> SharedState {
    Arc::new(RwLock::new(MockWorld::seed()))
}

pub fn build_mock_jwt(subject: &str, ttl_seconds: i64) -> String {
    let header = URL_SAFE_NO_PAD.encode(r#"{"alg":"HS256","typ":"JWT"}"#);
    let exp = Local::now().timestamp() + ttl_seconds;
    let payload_json = json!({
        "sub": subject,
        "studentId": MOCK_STUDENT_ID,
        "username": MOCK_STUDENT_CODE,
        "exp": exp
    })
    .to_string();
    let payload = URL_SAFE_NO_PAD.encode(payload_json);
    let signature = URL_SAFE_NO_PAD.encode("fc-mock-academic-signature");
    format!("{header}.{payload}.{signature}")
}

impl MockWorld {
    pub fn seed() -> Self {
        let departments = vec![
            Department { id: 12, code: "03".into(), name: "计算机与信息安全学院".into() },
            Department { id: 13, code: "02".into(), name: "信息与通信学院".into() },
            Department { id: 14, code: "07".into(), name: "数学与计算科学学院".into() },
            Department { id: 15, code: "08".into(), name: "电子工程与自动化学院".into() },
            Department { id: 16, code: "11".into(), name: "物理与光电工程学院".into() },
            Department { id: 17, code: "14".into(), name: "马克思主义学院".into() },
            Department { id: 18, code: "15".into(), name: "体育部".into() },
        ];

        let teachers = vec![
            Teacher { id: 301, code: "T0301".into(), name: "张伟".into(), department_id: 12, department_name: "计算机与信息安全学院".into() },
            Teacher { id: 302, code: "T0302".into(), name: "李明".into(), department_id: 12, department_name: "计算机与信息安全学院".into() },
            Teacher { id: 303, code: "T0303".into(), name: "王芳".into(), department_id: 16, department_name: "物理与光电工程学院".into() },
            Teacher { id: 304, code: "T0304".into(), name: "陈建国".into(), department_id: 14, department_name: "数学与计算科学学院".into() },
            Teacher { id: 305, code: "T0305".into(), name: "刘洋".into(), department_id: 13, department_name: "信息与通信学院".into() },
            Teacher { id: 306, code: "T0306".into(), name: "赵敏".into(), department_id: 12, department_name: "计算机与信息安全学院".into() },
            Teacher { id: 307, code: "T0307".into(), name: "周杰".into(), department_id: 15, department_name: "电子工程与自动化学院".into() },
            Teacher { id: 308, code: "T0308".into(), name: "孙丽".into(), department_id: 17, department_name: "马克思主义学院".into() },
            Teacher { id: 309, code: "T0309".into(), name: "黄强".into(), department_id: 18, department_name: "体育部".into() },
            Teacher { id: 310, code: "T0310".into(), name: "林晓东".into(), department_id: 12, department_name: "计算机与信息安全学院".into() },
        ];

        let turns = vec![
            SelectionTurn {
                id: 9101,
                name: "2026-2027学年第二学期正选（开发模拟开放）".into(),
                allow_enter: true,
                start_offset_hours: -2,
                end_offset_hours: 168,
                semester_id: 321,
                semester_name: "2026-2027学年第二学期".into(),
            },
            SelectionTurn {
                id: 9102,
                name: "2026-2027学年第二学期补退选（开发模拟即将开始）".into(),
                allow_enter: true,
                start_offset_hours: 2,
                end_offset_hours: 336,
                semester_id: 321,
                semester_name: "2026-2027学年第二学期".into(),
            },
            SelectionTurn {
                id: 9103,
                name: "2026-2027学年第一学期正选（开发模拟已结束）".into(),
                allow_enter: false,
                start_offset_hours: -720,
                end_offset_hours: -240,
                semester_id: 320,
                semester_name: "2026-2027学年第一学期".into(),
            },
        ];

        let mut lessons = BTreeMap::new();

        // Core hand-crafted lessons covering EVERY selection category & edge case
        let featured = vec![
            // 必修 - Already selected by default (can test Drop immediately!)
            MockLesson {
                id: 900101,
                semester_id: 321,
                code: "20262-CS201-01".into(),
                name_zh: "计算机2401-2402".into(),
                course_id: 1001,
                course_code: "CS201".into(),
                course_name: "数据结构与算法".into(),
                credits: 3.5,
                teachers: vec![(301, "张伟".into())],
                department_id: 12,
                department_name: "计算机与信息安全学院".into(),
                campus_id: 1,
                campus_name: "花江校区".into(),
                course_type_id: 1,
                course_type_name: "学科基础".into(),
                course_property_id: 1,
                course_property_name: "必修".into(),
                exam_mode_id: 1,
                exam_mode_name: "考试".into(),
                teach_lang: "中文".into(),
                compulsory: "COMPULSORY".into(),
                grade: 2024,
                week_start: 1,
                week_end: 16,
                weekdays: vec![1, 3],
                periods: vec![1, 2],
                room: "11教11201".into(),
                schedule_text: "1~16周 星期一 1~2节 花江校区 11教11201；1~16周 星期三 1~2节 花江校区 11教11201".into(),
                limit_count: 60,
                std_count: 48,
                total_periods: 56,
                remark: "模拟默认已选课程，可直接测试退课".into(),
                in_major_plan: true,
                in_retake: false,
                in_selection_turn: true,
                conflict_slot_key: Some("MON-1-2".into()),
                predicate_confirm_code: None,
            },
            // Same course, 2nd teaching class (tests folding same course name)
            MockLesson {
                id: 900102,
                semester_id: 321,
                code: "20262-CS201-02".into(),
                name_zh: "计算机2403-2404".into(),
                course_id: 1001,
                course_code: "CS201".into(),
                course_name: "数据结构与算法".into(),
                credits: 3.5,
                teachers: vec![(302, "李明".into())],
                department_id: 12,
                department_name: "计算机与信息安全学院".into(),
                campus_id: 1,
                campus_name: "花江校区".into(),
                course_type_id: 1,
                course_type_name: "学科基础".into(),
                course_property_id: 1,
                course_property_name: "必修".into(),
                exam_mode_id: 1,
                exam_mode_name: "考试".into(),
                teach_lang: "中文".into(),
                compulsory: "COMPULSORY".into(),
                grade: 2024,
                week_start: 1,
                week_end: 16,
                weekdays: vec![2, 4],
                periods: vec![3, 4],
                room: "11教11305".into(),
                schedule_text: "1~16周 星期二 3~4节 花江校区 11教11305；1~16周 星期四 3~4节 花江校区 11教11305".into(),
                limit_count: 60,
                std_count: 42,
                total_periods: 56,
                remark: "同名课程第二教学班".into(),
                in_major_plan: true,
                in_retake: false,
                in_selection_turn: true,
                conflict_slot_key: None,
                predicate_confirm_code: None,
            },
            // 必修 - Open & available for immediate selection
            MockLesson {
                id: 900103,
                semester_id: 321,
                code: "20262-CS301-01".into(),
                name_zh: "操作系统-01班".into(),
                course_id: 1002,
                course_code: "CS301".into(),
                course_name: "操作系统原理".into(),
                credits: 4.0,
                teachers: vec![(306, "赵敏".into())],
                department_id: 12,
                department_name: "计算机与信息安全学院".into(),
                campus_id: 1,
                campus_name: "花江校区".into(),
                course_type_id: 1,
                course_type_name: "专业核心".into(),
                course_property_id: 1,
                course_property_name: "必修".into(),
                exam_mode_id: 1,
                exam_mode_name: "考试".into(),
                teach_lang: "中文".into(),
                compulsory: "COMPULSORY".into(),
                grade: 2024,
                week_start: 1,
                week_end: 16,
                weekdays: vec![2, 4],
                periods: vec![1, 2],
                room: "17教17102".into(),
                schedule_text: "1~16周 星期二 1~2节 花江校区 17教17102；1~16周 星期四 1~2节 花江校区 17教17102".into(),
                limit_count: 80,
                std_count: 55,
                total_periods: 64,
                remark: "有余量，可直接测试选课".into(),
                in_major_plan: true,
                in_retake: false,
                in_selection_turn: true,
                conflict_slot_key: None,
                predicate_confirm_code: None,
            },
            // 实践 - Open & available
            MockLesson {
                id: 900104,
                semester_id: 321,
                code: "20262-CS305-01".into(),
                name_zh: "软件工程课程设计-01".into(),
                course_id: 1003,
                course_code: "CS305".into(),
                course_name: "软件工程课程设计".into(),
                credits: 2.0,
                teachers: vec![(310, "林晓东".into())],
                department_id: 12,
                department_name: "计算机与信息安全学院".into(),
                campus_id: 1,
                campus_name: "花江校区".into(),
                course_type_id: 2,
                course_type_name: "集中实践".into(),
                course_property_id: 2,
                course_property_name: "实践".into(),
                exam_mode_id: 2,
                exam_mode_name: "考查".into(),
                teach_lang: "中文".into(),
                compulsory: "COMPULSORY".into(),
                grade: 2024,
                week_start: 10,
                week_end: 16,
                weekdays: vec![5],
                periods: vec![5, 6, 7, 8],
                room: "第5教学楼5201".into(),
                schedule_text: "10~16周 星期五 5~8节 花江校区 第5教学楼5201".into(),
                limit_count: 45,
                std_count: 29,
                total_periods: 32,
                remark: "实践类课程".into(),
                in_major_plan: true,
                in_retake: false,
                in_selection_turn: true,
                conflict_slot_key: None,
                predicate_confirm_code: None,
            },
            // 专业限选 - FULL (60/60) for testing Waitlist / Auto-Selection capacity monitoring!
            MockLesson {
                id: 900105,
                semester_id: 321,
                code: "20262-CS402-01".into(),
                name_zh: "分布式系统-热门满课班".into(),
                course_id: 1004,
                course_code: "CS402".into(),
                course_name: "分布式系统与云计算".into(),
                credits: 2.5,
                teachers: vec![(301, "张伟".into()), (310, "林晓东".into())],
                department_id: 12,
                department_name: "计算机与信息安全学院".into(),
                campus_id: 1,
                campus_name: "花江校区".into(),
                course_type_id: 3,
                course_type_name: "专业限选".into(),
                course_property_id: 3,
                course_property_name: "专业限选".into(),
                exam_mode_id: 1,
                exam_mode_name: "考试".into(),
                teach_lang: "双语".into(),
                compulsory: "ELECTIVE".into(),
                grade: 2024,
                week_start: 1,
                week_end: 16,
                weekdays: vec![3],
                periods: vec![5, 6],
                room: "11教11408".into(),
                schedule_text: "1~16周 星期三 5~6节 花江校区 11教11408".into(),
                limit_count: 60,
                std_count: 60,
                total_periods: 40,
                remark: "默认已满（60/60），可用于测试满课候补；可在开发源面板一键释放空位".into(),
                in_major_plan: true,
                in_retake: false,
                in_selection_turn: true,
                conflict_slot_key: None,
                predicate_confirm_code: None,
            },
            // 专业任选 - Open
            MockLesson {
                id: 900106,
                semester_id: 321,
                code: "20262-CS418-01".into(),
                name_zh: "Rust 系统编程实践-01".into(),
                course_id: 1005,
                course_code: "CS418".into(),
                course_name: "Rust 系统编程实践".into(),
                credits: 2.0,
                teachers: vec![(302, "李明".into())],
                department_id: 12,
                department_name: "计算机与信息安全学院".into(),
                campus_id: 1,
                campus_name: "花江校区".into(),
                course_type_id: 4,
                course_type_name: "专业任选".into(),
                course_property_id: 4,
                course_property_name: "专业任选".into(),
                exam_mode_id: 2,
                exam_mode_name: "考查".into(),
                teach_lang: "中文".into(),
                compulsory: "ELECTIVE".into(),
                grade: 2024,
                week_start: 1,
                week_end: 16,
                weekdays: vec![4],
                periods: vec![7, 8],
                room: "17教17304".into(),
                schedule_text: "1~16周 星期四 7~8节 花江校区 17教17304".into(),
                limit_count: 50,
                std_count: 37,
                total_periods: 32,
                remark: "专业任选课程".into(),
                in_major_plan: true,
                in_retake: false,
                in_selection_turn: true,
                conflict_slot_key: None,
                predicate_confirm_code: None,
            },
            // 通识 - Open (金鸡岭校区)
            MockLesson {
                id: 900107,
                semester_id: 321,
                code: "20262-GE109-01".into(),
                name_zh: "科技史与人文思维-01".into(),
                course_id: 1006,
                course_code: "GE109".into(),
                course_name: "科技史与人文思维".into(),
                credits: 1.5,
                teachers: vec![(308, "孙丽".into())],
                department_id: 17,
                department_name: "马克思主义学院".into(),
                campus_id: 2,
                campus_name: "金鸡岭校区".into(),
                course_type_id: 5,
                course_type_name: "通识选修".into(),
                course_property_id: 5,
                course_property_name: "通识".into(),
                exam_mode_id: 2,
                exam_mode_name: "考查".into(),
                teach_lang: "中文".into(),
                compulsory: "ELECTIVE".into(),
                grade: 2024,
                week_start: 1,
                week_end: 12,
                weekdays: vec![5],
                periods: vec![9, 10],
                room: "3教3205".into(),
                schedule_text: "1~12周 星期五 9~10节 金鸡岭校区 3教3205".into(),
                limit_count: 120,
                std_count: 98,
                total_periods: 24,
                remark: "通识核心课程".into(),
                in_major_plan: true,
                in_retake: false,
                in_selection_turn: true,
                conflict_slot_key: None,
                predicate_confirm_code: None,
            },
            // Time conflict test course (conflicts with 900101 MON-1-2)
            MockLesson {
                id: 900108,
                semester_id: 321,
                code: "20262-EE210-01".into(),
                name_zh: "数字逻辑（周一冲突测试班）".into(),
                course_id: 1007,
                course_code: "EE210".into(),
                course_name: "数字逻辑电路".into(),
                credits: 3.0,
                teachers: vec![(307, "周杰".into())],
                department_id: 15,
                department_name: "电子工程与自动化学院".into(),
                campus_id: 1,
                campus_name: "花江校区".into(),
                course_type_id: 1,
                course_type_name: "学科基础".into(),
                course_property_id: 4,
                course_property_name: "专业任选".into(),
                exam_mode_id: 1,
                exam_mode_name: "考试".into(),
                teach_lang: "中文".into(),
                compulsory: "ELECTIVE".into(),
                grade: 2024,
                week_start: 1,
                week_end: 16,
                weekdays: vec![1],
                periods: vec![1, 2],
                room: "1教1105".into(),
                schedule_text: "1~16周 星期一 1~2节 花江校区 1教1105".into(),
                limit_count: 70,
                std_count: 35,
                total_periods: 48,
                remark: "与默认已选的《数据结构与算法》时间冲突，可用于测试冲突报错".into(),
                in_major_plan: true,
                in_retake: false,
                in_selection_turn: true,
                conflict_slot_key: Some("MON-1-2".into()),
                predicate_confirm_code: None,
            },
            // Predicate extra confirmation test course
            MockLesson {
                id: 900109,
                semester_id: 321,
                code: "20262-PE204-01".into(),
                name_zh: "羽毛球提高班（需确认测试）".into(),
                course_id: 1008,
                course_code: "PE204".into(),
                course_name: "大学体育（羽毛球）".into(),
                credits: 1.0,
                teachers: vec![(309, "黄强".into())],
                department_id: 18,
                department_name: "体育部".into(),
                campus_id: 1,
                campus_name: "花江校区".into(),
                course_type_id: 5,
                course_type_name: "通识必修".into(),
                course_property_id: 5,
                course_property_name: "通识".into(),
                exam_mode_id: 2,
                exam_mode_name: "考查".into(),
                teach_lang: "中文".into(),
                compulsory: "ELECTIVE".into(),
                grade: 2024,
                week_start: 1,
                week_end: 16,
                weekdays: vec![3],
                periods: vec![7, 8],
                room: "体育馆羽毛球场".into(),
                schedule_text: "1~16周 星期三 7~8节 花江校区 体育馆羽毛球场".into(),
                limit_count: 35,
                std_count: 20,
                total_periods: 32,
                remark: "触发条件校验 ATTEND 额外确认提示".into(),
                in_major_plan: true,
                in_retake: false,
                in_selection_turn: true,
                conflict_slot_key: None,
                predicate_confirm_code: Some("ATTEND".into()),
            },
            // Retake course (重修选课 tab)
            MockLesson {
                id: 900110,
                semester_id: 321,
                code: "20262-MA102-R1".into(),
                name_zh: "高等数学（下）重修班-01".into(),
                course_id: 1009,
                course_code: "MA102".into(),
                course_name: "高等数学（下）".into(),
                credits: 5.0,
                teachers: vec![(304, "陈建国".into())],
                department_id: 14,
                department_name: "数学与计算科学学院".into(),
                campus_id: 1,
                campus_name: "花江校区".into(),
                course_type_id: 1,
                course_type_name: "学科基础".into(),
                course_property_id: 1,
                course_property_name: "必修".into(),
                exam_mode_id: 1,
                exam_mode_name: "考试".into(),
                teach_lang: "中文".into(),
                compulsory: "COMPULSORY".into(),
                grade: 2023,
                week_start: 1,
                week_end: 16,
                weekdays: vec![6],
                periods: vec![1, 2, 3, 4],
                room: "11教11101".into(),
                schedule_text: "1~16周 星期六 1~4节 花江校区 11教11101".into(),
                limit_count: 90,
                std_count: 41,
                total_periods: 80,
                remark: "重修专用教学班".into(),
                in_major_plan: false,
                in_retake: true,
                in_selection_turn: true,
                conflict_slot_key: None,
                predicate_confirm_code: None,
            },
            // Extra selectable course in "all" tab (not in major plan)
            MockLesson {
                id: 900111,
                semester_id: 321,
                code: "20262-IC308-01".into(),
                name_zh: "信号与系统-01".into(),
                course_id: 1010,
                course_code: "IC308".into(),
                course_name: "信号与线性系统".into(),
                credits: 3.5,
                teachers: vec![(305, "刘洋".into())],
                department_id: 13,
                department_name: "信息与通信学院".into(),
                campus_id: 1,
                campus_name: "花江校区".into(),
                course_type_id: 1,
                course_type_name: "专业核心".into(),
                course_property_id: 3,
                course_property_name: "专业限选".into(),
                exam_mode_id: 1,
                exam_mode_name: "考试".into(),
                teach_lang: "中文".into(),
                compulsory: "ELECTIVE".into(),
                grade: 2024,
                week_start: 1,
                week_end: 16,
                weekdays: vec![2],
                periods: vec![5, 6],
                room: "2教2204".into(),
                schedule_text: "1~16周 星期二 5~6节 花江校区 2教2204".into(),
                limit_count: 75,
                std_count: 52,
                total_periods: 56,
                remark: "跨学院可选课程".into(),
                in_major_plan: false,
                in_retake: false,
                in_selection_turn: true,
                conflict_slot_key: None,
                predicate_confirm_code: None,
            },
        ];

        for lesson in featured {
            lessons.insert(lesson.id, lesson);
        }

        // Generate 115 additional whole-school catalog lessons for semester 321 (total 126 -> tests multi-page refresh!)
        let catalog_templates = [
            ("计算机网络", "CS302", 3.5, 12, "计算机与信息安全学院", "专业核心", "必修", 1, "花江校区"),
            ("数据库系统原理", "CS303", 3.0, 12, "计算机与信息安全学院", "专业核心", "必修", 1, "花江校区"),
            ("人工智能导论", "CS320", 2.5, 12, "计算机与信息安全学院", "专业限选", "专业限选", 1, "花江校区"),
            ("编译原理", "CS310", 3.0, 12, "计算机与信息安全学院", "专业核心", "必修", 1, "花江校区"),
            ("通信原理", "IC301", 4.0, 13, "信息与通信学院", "专业核心", "必修", 1, "花江校区"),
            ("嵌入式系统设计", "EE312", 3.0, 15, "电子工程与自动化学院", "专业限选", "专业限选", 1, "花江校区"),
            ("概率论与数理统计", "MA203", 3.0, 14, "数学与计算科学学院", "学科基础", "必修", 1, "花江校区"),
            ("线性代数", "MA104", 2.5, 14, "数学与计算科学学院", "学科基础", "必修", 2, "金鸡岭校区"),
            ("大学物理（下）", "PHY202", 3.5, 16, "物理与光电工程学院", "学科基础", "必修", 1, "花江校区"),
            ("光电传感技术", "PHY315", 2.0, 16, "物理与光电工程学院", "专业任选", "专业任选", 2, "金鸡岭校区"),
            ("马克思主义基本原理", "MAR201", 3.0, 17, "马克思主义学院", "通识必修", "通识", 1, "花江校区"),
            ("创新创业基础", "GE210", 1.5, 17, "马克思主义学院", "通识选修", "通识", 2, "金鸡岭校区"),
        ];
        let weekday_names = ["一", "二", "三", "四", "五", "六", "日"];

        for idx in 0..115i64 {
            let tpl = &catalog_templates[(idx as usize) % catalog_templates.len()];
            let class_num = (idx / catalog_templates.len() as i64) + 1;
            let lesson_id = 910001 + idx;
            let teacher = &teachers[(idx as usize) % teachers.len()];
            let weekday = (idx % 5) + 1;
            let period_start = ((idx % 4) * 2) + 1;
            let period_end = period_start + 1;
            let limit = 40 + (idx % 5) * 15;
            let std_count = if idx % 7 == 0 { limit } else { (limit * 3 / 5 + idx % 10).min(limit - 1) };
            let building = if tpl.7 == 1 { 11 + (idx % 7) } else { 1 + (idx % 4) };
            let room = format!("{}教{}0{}", building, building, (idx % 9) + 1);
            let schedule_text = format!(
                "1~16周 星期{} {}~{}节 {} {}",
                weekday_names[(weekday - 1) as usize],
                period_start,
                period_end,
                tpl.8,
                room
            );
            lessons.insert(
                lesson_id,
                MockLesson {
                    id: lesson_id,
                    semester_id: 321,
                    code: format!("20262-{}-{:02}", tpl.1, class_num),
                    name_zh: format!("{}-{:02}班", tpl.0, class_num),
                    course_id: 2000 + (idx % catalog_templates.len() as i64),
                    course_code: tpl.1.into(),
                    course_name: tpl.0.into(),
                    credits: tpl.2,
                    teachers: vec![(teacher.id, teacher.name.clone())],
                    department_id: tpl.3,
                    department_name: tpl.4.into(),
                    campus_id: tpl.7,
                    campus_name: tpl.8.into(),
                    course_type_id: 1 + (idx % 5),
                    course_type_name: tpl.5.into(),
                    course_property_id: 1 + (idx % 5),
                    course_property_name: tpl.6.into(),
                    exam_mode_id: if idx % 3 == 0 { 2 } else { 1 },
                    exam_mode_name: if idx % 3 == 0 { "考查".into() } else { "考试".into() },
                    teach_lang: "中文".into(),
                    compulsory: if tpl.6 == "必修" { "COMPULSORY".into() } else { "ELECTIVE".into() },
                    grade: 2024 - (idx % 3),
                    week_start: 1,
                    week_end: 16,
                    weekdays: vec![weekday],
                    periods: vec![period_start, period_end],
                    room,
                    schedule_text,
                    limit_count: limit,
                    std_count,
                    total_periods: (tpl.2 * 16.0) as i64,
                    remark: String::new(),
                    in_major_plan: false,
                    in_retake: false,
                    in_selection_turn: idx < 12, // First 12 also selectable in the open turn!
                    conflict_slot_key: None,
                    predicate_confirm_code: None,
                },
            );
        }

        // Previous semester (320) sample catalog courses
        for idx in 0..12i64 {
            let tpl = &catalog_templates[(idx as usize) % catalog_templates.len()];
            let lesson_id = 890001 + idx;
            let teacher = &teachers[(idx as usize) % teachers.len()];
            lessons.insert(
                lesson_id,
                MockLesson {
                    id: lesson_id,
                    semester_id: 320,
                    code: format!("20261-{}-01", tpl.1),
                    name_zh: format!("{}-上学期01班", tpl.0),
                    course_id: 2000 + idx,
                    course_code: tpl.1.into(),
                    course_name: tpl.0.into(),
                    credits: tpl.2,
                    teachers: vec![(teacher.id, teacher.name.clone())],
                    department_id: tpl.3,
                    department_name: tpl.4.into(),
                    campus_id: tpl.7,
                    campus_name: tpl.8.into(),
                    course_type_id: 1,
                    course_type_name: tpl.5.into(),
                    course_property_id: 1,
                    course_property_name: tpl.6.into(),
                    exam_mode_id: 1,
                    exam_mode_name: "考试".into(),
                    teach_lang: "中文".into(),
                    compulsory: "COMPULSORY".into(),
                    grade: 2024,
                    week_start: 1,
                    week_end: 16,
                    weekdays: vec![(idx % 5) + 1],
                    periods: vec![1, 2],
                    room: "11教11202".into(),
                    schedule_text: format!("1~16周 星期{} 1~2节 {} 11教11202", weekday_names[(idx % 5) as usize], tpl.8),
                    limit_count: 60,
                    std_count: 58,
                    total_periods: 48,
                    remark: "上一学期归档开课数据".into(),
                    in_major_plan: false,
                    in_retake: false,
                    in_selection_turn: false,
                    conflict_slot_key: None,
                    predicate_confirm_code: None,
                },
            );
        }

        let mut selected_by_turn: HashMap<i64, HashSet<i64>> = HashMap::new();
        selected_by_turn.insert(9101, HashSet::from([900101]));
        selected_by_turn.insert(9102, HashSet::new());
        selected_by_turn.insert(9103, HashSet::from([900101]));

        // Lab selection seed data
        let lab_semesters = vec![
            LabSemester { value: "321".into(), text: "2026-2027学年第二学期".into() },
            LabSemester { value: "320".into(), text: "2026-2027学年第一学期".into() },
        ];

        let lab_courses = vec![
            // Course 1: Group selection mode (Open + Full + Upcoming + Ended)
            LabCourse {
                id: "lab-task-101".into(),
                semester: "321".into(),
                course_name: "大学物理实验（下）".into(),
                course_code: "PHY202L".into(),
                task_name: "大学物理实验（下）-整组选课模式".into(),
                teacher_name: "王芳".into(),
                class_name: "2024级物理实验班".into(),
                grade_name: "2024".into(),
                mode: LabCourseMode::Groups(vec![
                    LabGroup {
                        id: "grp-101-a".into(),
                        name: "A组（周二下午 · 可选有余量）".into(),
                        begin_offset_hours: -24,
                        end_offset_hours: 168,
                        has_select: false,
                        select_count: 18,
                        max_count: 30,
                        items: vec![
                            ("迈克尔逊干涉仪实验".into(), "第5周 星期二 5~6节 物理实验楼A301".into()),
                            ("分光计的调节与使用".into(), "第7周 星期二 5~6节 物理实验楼A302".into()),
                            ("霍尔效应测量磁场".into(), "第9周 星期二 5~6节 物理实验楼A305".into()),
                        ],
                    },
                    LabGroup {
                        id: "grp-101-b".into(),
                        name: "B组（周四上午 · 满员可候补）".into(),
                        begin_offset_hours: -24,
                        end_offset_hours: 168,
                        has_select: false,
                        select_count: 30,
                        max_count: 30,
                        items: vec![
                            ("迈克尔逊干涉仪实验".into(), "第5周 星期四 3~4节 物理实验楼A301".into()),
                            ("分光计的调节与使用".into(), "第7周 星期四 3~4节 物理实验楼A302".into()),
                            ("霍尔效应测量磁场".into(), "第9周 星期四 3~4节 物理实验楼A305".into()),
                        ],
                    },
                    LabGroup {
                        id: "grp-101-c".into(),
                        name: "C组（周五下午 · 尚未开始）".into(),
                        begin_offset_hours: 4,
                        end_offset_hours: 240,
                        has_select: false,
                        select_count: 0,
                        max_count: 30,
                        items: vec![
                            ("迈克尔逊干涉仪实验".into(), "第6周 星期五 5~6节 物理实验楼A301".into()),
                            ("分光计的调节与使用".into(), "第8周 星期五 5~6节 物理实验楼A302".into()),
                        ],
                    },
                    LabGroup {
                        id: "grp-101-d".into(),
                        name: "D组（已结束选课）".into(),
                        begin_offset_hours: -240,
                        end_offset_hours: -12,
                        has_select: false,
                        select_count: 25,
                        max_count: 30,
                        items: vec![("迈克尔逊干涉仪实验".into(), "第3周 星期一 5~6节 物理实验楼A301".into())],
                    },
                ]),
            },
            // Course 2: Individual subject slot-bundle selection mode
            LabCourse {
                id: "lab-task-102".into(),
                semester: "321".into(),
                course_name: "电工电子技术实验".into(),
                course_code: "EE208L".into(),
                task_name: "电工电子技术实验-单项时间组合模式".into(),
                teacher_name: "周杰".into(),
                class_name: "2024级电子实验班".into(),
                grade_name: "2024".into(),
                mode: LabCourseMode::Subjects(vec![
                    LabSubjectCategory {
                        category_type: "必做实验".into(),
                        need_complete: 3,
                        subjects: vec![
                            LabSubject {
                                id: "subj-201".into(),
                                name: "实验一：基尔霍夫定律与叠加定理（默认已选，可测退课）".into(),
                                selected_item_string: "第5周 星期三 5~6节 电工实验楼B201".into(),
                                selected_slot_item_ids: Some("item-201-a".into()),
                                slots: vec![
                                    LabSlot {
                                        slot_id: "slot-201-a".into(),
                                        entries: vec![LabSlotEntry {
                                            id: "item-201-a".into(),
                                            week_num: 5,
                                            week_and_date: "星期三".into(),
                                            lesson_begin: 5,
                                            lesson_end: 6,
                                            tec_name: "周杰".into(),
                                            room_name: "电工实验楼B201".into(),
                                        }],
                                        is_full: false,
                                        is_ending: false,
                                        not_begin: false,
                                        is_conflict: false,
                                        is_theory_conflict: false,
                                    },
                                ],
                            },
                            LabSubject {
                                id: "subj-202".into(),
                                name: "实验二：单管共射放大电路测试".into(),
                                selected_item_string: String::new(),
                                selected_slot_item_ids: None,
                                slots: vec![
                                    LabSlot {
                                        slot_id: "slot-202-open".into(),
                                        entries: vec![LabSlotEntry {
                                            id: "item-202-1".into(),
                                            week_num: 6,
                                            week_and_date: "星期二".into(),
                                            lesson_begin: 7,
                                            lesson_end: 8,
                                            tec_name: "周杰".into(),
                                            room_name: "电工实验楼B204".into(),
                                        }],
                                        is_full: false,
                                        is_ending: false,
                                        not_begin: false,
                                        is_conflict: false,
                                        is_theory_conflict: false,
                                    },
                                    LabSlot {
                                        slot_id: "slot-202-full".into(),
                                        entries: vec![LabSlotEntry {
                                            id: "item-202-2".into(),
                                            week_num: 6,
                                            week_and_date: "星期四".into(),
                                            lesson_begin: 5,
                                            lesson_end: 6,
                                            tec_name: "周杰".into(),
                                            room_name: "电工实验楼B204".into(),
                                        }],
                                        is_full: true,
                                        is_ending: false,
                                        not_begin: false,
                                        is_conflict: false,
                                        is_theory_conflict: false,
                                    },
                                    LabSlot {
                                        slot_id: "slot-202-theory-conflict".into(),
                                        entries: vec![LabSlotEntry {
                                            id: "item-202-3".into(),
                                            week_num: 6,
                                            week_and_date: "星期一".into(),
                                            lesson_begin: 1,
                                            lesson_end: 2,
                                            tec_name: "周杰".into(),
                                            room_name: "电工实验楼B204".into(),
                                        }],
                                        is_full: false,
                                        is_ending: false,
                                        not_begin: false,
                                        is_conflict: false,
                                        is_theory_conflict: true,
                                    },
                                ],
                            },
                            LabSubject {
                                id: "subj-203".into(),
                                name: "实验三：综合数字系统设计（两时段组合包）".into(),
                                selected_item_string: String::new(),
                                selected_slot_item_ids: None,
                                slots: vec![
                                    LabSlot {
                                        slot_id: "slot-203-bundle".into(),
                                        entries: vec![
                                            LabSlotEntry {
                                                id: "item-203-1a".into(),
                                                week_num: 8,
                                                week_and_date: "星期三".into(),
                                                lesson_begin: 7,
                                                lesson_end: 8,
                                                tec_name: "刘洋".into(),
                                                room_name: "电子创新实验室C301".into(),
                                            },
                                            LabSlotEntry {
                                                id: "item-203-1b".into(),
                                                week_num: 9,
                                                week_and_date: "星期三".into(),
                                                lesson_begin: 7,
                                                lesson_end: 8,
                                                tec_name: "刘洋".into(),
                                                room_name: "电子创新实验室C301".into(),
                                            },
                                        ],
                                        is_full: false,
                                        is_ending: false,
                                        not_begin: false,
                                        is_conflict: false,
                                        is_theory_conflict: false,
                                    },
                                ],
                            },
                        ],
                    },
                    LabSubjectCategory {
                        category_type: "选做实验".into(),
                        need_complete: 1,
                        subjects: vec![LabSubject {
                            id: "subj-204".into(),
                            name: "选做：FPGA 串口通信实验".into(),
                            selected_item_string: String::new(),
                            selected_slot_item_ids: None,
                            slots: vec![LabSlot {
                                slot_id: "slot-204-open".into(),
                                entries: vec![LabSlotEntry {
                                    id: "item-204-1".into(),
                                    week_num: 11,
                                    week_and_date: "星期五".into(),
                                    lesson_begin: 3,
                                    lesson_end: 4,
                                    tec_name: "林晓东".into(),
                                    room_name: "计算机实验中心408".into(),
                                }],
                                is_full: false,
                                is_ending: false,
                                not_begin: false,
                                is_conflict: false,
                                is_theory_conflict: false,
                            }],
                        }],
                    },
                ]),
            },
            // Course 3: Already-selected group (can immediately test group drop!)
            LabCourse {
                id: "lab-task-103".into(),
                semester: "321".into(),
                course_name: "计算机组成原理实验".into(),
                course_code: "CS206L".into(),
                task_name: "计算机组成原理实验-已选整组可测退课".into(),
                teacher_name: "张伟".into(),
                class_name: "计算机2401".into(),
                grade_name: "2024".into(),
                mode: LabCourseMode::Groups(vec![
                    LabGroup {
                        id: "grp-103-a".into(),
                        name: "第1组（默认已选）".into(),
                        begin_offset_hours: -48,
                        end_offset_hours: 120,
                        has_select: true,
                        select_count: 24,
                        max_count: 35,
                        items: vec![
                            ("ALU 算术逻辑单元设计".into(), "第6周 星期一 5~6节 计算机实验楼202".into()),
                            ("单周期 CPU 仿真实现".into(), "第10周 星期一 5~6节 计算机实验楼202".into()),
                        ],
                    },
                    LabGroup {
                        id: "grp-103-b".into(),
                        name: "第2组（备用可选）".into(),
                        begin_offset_hours: -48,
                        end_offset_hours: 120,
                        has_select: false,
                        select_count: 15,
                        max_count: 35,
                        items: vec![
                            ("ALU 算术逻辑单元设计".into(), "第6周 星期三 5~6节 计算机实验楼202".into()),
                            ("单周期 CPU 仿真实现".into(), "第10周 星期三 5~6节 计算机实验楼202".into()),
                        ],
                    },
                ]),
            },
            // Previous semester course (320)
            LabCourse {
                id: "lab-task-099".into(),
                semester: "320".into(),
                course_name: "大学物理实验（上）".into(),
                course_code: "PHY102L".into(),
                task_name: "大学物理实验（上）-历史学期".into(),
                teacher_name: "王芳".into(),
                class_name: "2024级物理实验班".into(),
                grade_name: "2024".into(),
                mode: LabCourseMode::Groups(vec![LabGroup {
                    id: "grp-099-a".into(),
                    name: "历史已选分组".into(),
                    begin_offset_hours: -1200,
                    end_offset_hours: -900,
                    has_select: true,
                    select_count: 30,
                    max_count: 30,
                    items: vec![("拉伸法测杨氏模量".into(), "第4周 星期二 5~6节 物理实验楼A201".into())],
                }]),
            },
        ];

        Self {
            config: MockConfig::default(),
            departments,
            teachers,
            turns,
            lessons,
            selected_by_turn,
            next_op_id: 1,
            predicate_ops: HashMap::new(),
            action_ops: HashMap::new(),
            lab_semesters,
            lab_courses,
        }
    }

    pub fn alloc_op_id(&mut self, prefix: &str) -> String {
        let id = self.next_op_id;
        self.next_op_id += 1;
        format!("{prefix}-{id}")
    }
}
