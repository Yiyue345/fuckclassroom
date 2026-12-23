use crate::state::{
    build_mock_jwt, LabCourseMode, SharedState, MOCK_LAB_ACCESS_TOKEN, MOCK_STUDENT_CODE,
    MOCK_STUDENT_ID, MOCK_STUDENT_NAME,
};
use crate::{html_response, json_response, HttpResponse};
use chrono::{Duration, Local};
use http::StatusCode;
use serde_json::{json, Value};
use std::collections::HashMap;
use url::form_urlencoded;

fn parse_query(query: &str) -> HashMap<String, String> {
    form_urlencoded::parse(query.as_bytes())
        .into_owned()
        .collect()
}

fn lab_ok(result: Value) -> HttpResponse {
    json_response(
        StatusCode::OK,
        &json!({ "success": true, "message": "操作成功", "result": result }),
    )
}

fn lab_err(message: &str) -> HttpResponse {
    json_response(
        StatusCode::OK,
        &json!({ "success": false, "message": message, "result": Value::Null }),
    )
}

pub fn handle_lab_entry(state: &SharedState) -> HttpResponse {
    let world = state.read().expect("mock state lock");
    if world.config.force_auth_expired {
        return html_response(
            StatusCode::OK,
            "<html><head><title>统一身份认证</title></head><body>authserver/login</body></html>",
            None,
        );
    }
    let edu_token = build_mock_jwt(MOCK_STUDENT_CODE, 3600);
    let html = format!(
        r#"<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>智慧实验教学入口 (开发模拟源)</title></head>
<body>
  <iframe src="/guet-lab-web/#/course/stu?token={edu_token}"></iframe>
</body>
</html>"#
    );
    html_response(StatusCode::OK, &html, None)
}

pub fn handle_lab_api(
    state: &SharedState,
    subpath: &str,
    query: &str,
    access_token: Option<&str>,
) -> Option<HttpResponse> {
    let params = parse_query(query);
    let path = subpath.trim_start_matches('/');

    {
        let world = state.read().expect("mock state lock");
        if world.config.force_auth_expired {
            return Some(lab_err("登录会话已失效，请重新登录"));
        }
    }

    if path == "api/authentication/getAccessTokenByEduToken" {
        let token = params.get("token").map(|s| s.as_str()).unwrap_or("");
        if token.split('.').count() != 3 {
            return Some(lab_err("无效的 edu token"));
        }
        return Some(lab_ok(json!({
            "token": MOCK_LAB_ACCESS_TOKEN,
            "userInfo": {
                "id": MOCK_STUDENT_ID.to_string(),
                "username": MOCK_STUDENT_CODE,
                "realname": MOCK_STUDENT_NAME
            }
        })));
    }

    if access_token.is_none_or(|t| t.trim().is_empty()) {
        return Some(lab_err("缺少 X-Access-Token，请重新登录"));
    }

    match path {
        "mesTeacherCalendar/mesTeacherCalendar/getTeachCalendarOptions" => {
            let world = state.read().expect("mock state lock");
            let list: Vec<Value> = world
                .lab_semesters
                .iter()
                .map(|s| json!({ "value": s.value, "text": s.text, "label": s.text }))
                .collect();
            Some(lab_ok(Value::Array(list)))
        }
        "experiment/mesTeachTask/queryListByStuId" => {
            let semester = params.get("teacherCalendarId").map(|s| s.as_str()).unwrap_or("321");
            let page_no = params
                .get("pageNo")
                .and_then(|v| v.parse::<usize>().ok())
                .unwrap_or(1)
                .max(1);
            let page_size = params
                .get("pageSize")
                .and_then(|v| v.parse::<usize>().ok())
                .unwrap_or(30)
                .clamp(1, 100);

            let world = state.read().expect("mock state lock");
            let matched: Vec<Value> = world
                .lab_courses
                .iter()
                .filter(|c| semester.is_empty() || c.semester == semester)
                .map(|c| {
                    json!({
                        "id": c.id,
                        "courseName": c.course_name,
                        "taskName": c.task_name,
                        "name": c.course_name,
                        "courseCode": c.course_code,
                        "taskCode": c.course_code,
                        "code": c.course_code,
                        "teacherName": c.teacher_name,
                        "teacher": c.teacher_name,
                        "className": c.class_name,
                        "gradeName": c.grade_name
                    })
                })
                .collect();
            let total = matched.len();
            let start = (page_no - 1).saturating_mul(page_size);
            let records: Vec<Value> = matched.into_iter().skip(start).take(page_size).collect();
            Some(lab_ok(json!({ "records": records, "total": total })))
        }
        "experiment/mesTeachTask/queryStuCourseCountInfo" => {
            let semester = params.get("teacherCalendarId").map(|s| s.as_str()).unwrap_or("321");
            let world = state.read().expect("mock state lock");
            let courses: Vec<_> = world
                .lab_courses
                .iter()
                .filter(|c| semester.is_empty() || c.semester == semester)
                .collect();
            let selected = courses
                .iter()
                .filter(|c| match &c.mode {
                    LabCourseMode::Groups(groups) => groups.iter().any(|g| g.has_select),
                    LabCourseMode::Subjects(cats) => cats.iter().any(|cat| cat.selected_count() > 0),
                })
                .count();
            Some(lab_ok(json!({ "total": courses.len(), "selected": selected })))
        }
        "experiment/mesTeachTask/getSubjectSelectionList" => {
            let task_id = params.get("taskId").map(|s| s.as_str()).unwrap_or("");
            let world = state.read().expect("mock state lock");
            let Some(course) = world.lab_courses.iter().find(|c| c.id == task_id) else {
                return Some(lab_err("未找到对应的实验教学任务"));
            };
            let list: Vec<Value> = match &course.mode {
                LabCourseMode::Groups(groups) => groups.iter().map(|g| g.to_json()).collect(),
                LabCourseMode::Subjects(cats) => cats.iter().map(|cat| cat.to_json()).collect(),
            };
            Some(lab_ok(Value::Array(list)))
        }
        "schedule/ScheduleItemBySubject/getItemListToSelect" => {
            let task_id = params.get("taskId").map(|s| s.as_str()).unwrap_or("");
            let subject_id = params.get("subjectId").map(|s| s.as_str()).unwrap_or("");
            let world = state.read().expect("mock state lock");
            let Some(course) = world.lab_courses.iter().find(|c| c.id == task_id) else {
                return Some(lab_err("未找到对应的实验教学任务"));
            };
            let LabCourseMode::Subjects(cats) = &course.mode else {
                return Some(lab_err("当前实验课程为整组选课模式，不支持按实验时间组合查询"));
            };
            let Some(subject) = cats
                .iter()
                .flat_map(|cat| cat.subjects.iter())
                .find(|s| s.id == subject_id)
            else {
                return Some(lab_err("未找到对应的实验项目"));
            };
            let slots: Vec<Value> = subject.slots.iter().map(|slot| slot.to_json()).collect();
            Some(lab_ok(Value::Array(slots)))
        }
        "schedule/ScheduleItemBySubject/stuSelectGroup" => {
            let task_id = params.get("taskId").map(|s| s.as_str()).unwrap_or("");
            let group_id = params.get("groupId").map(|s| s.as_str()).unwrap_or("");
            let mut world = state.write().expect("mock state lock");
            let Some(course) = world.lab_courses.iter_mut().find(|c| c.id == task_id) else {
                return Some(lab_err("未找到对应的实验教学任务"));
            };
            let LabCourseMode::Groups(groups) = &mut course.mode else {
                return Some(lab_err("该课程不是整组选课模式"));
            };
            if groups.iter().any(|g| g.has_select) {
                return Some(lab_err("该实验课程已选择分组，请先退选原分组"));
            }
            let Some(group) = groups.iter_mut().find(|g| g.id == group_id) else {
                return Some(lab_err("未找到对应的实验分组"));
            };
            let now = Local::now();
            let begin = now + Duration::hours(group.begin_offset_hours);
            let end = now + Duration::hours(group.end_offset_hours);
            if now < begin {
                return Some(lab_err("该实验分组尚未开始选课"));
            }
            if now > end {
                return Some(lab_err("该实验分组选课已结束"));
            }
            if group.select_count >= group.max_count {
                return Some(lab_err("该实验分组名额已满"));
            }
            group.has_select = true;
            group.select_count += 1;
            Some(lab_ok(json!("整组选课成功（开发模拟源）")))
        }
        "schedule/ScheduleItemBySubject/stuSelectItem" => {
            let task_id = params.get("taskId").map(|s| s.as_str()).unwrap_or("");
            let item_ids = params.get("itemIds").map(|s| s.as_str()).unwrap_or("");
            let mut world = state.write().expect("mock state lock");
            let Some(course) = world.lab_courses.iter_mut().find(|c| c.id == task_id) else {
                return Some(lab_err("未找到对应的实验教学任务"));
            };
            let LabCourseMode::Subjects(cats) = &mut course.mode else {
                return Some(lab_err("该课程不是单项实验选课模式"));
            };
            for cat in cats.iter_mut() {
                let already_selected = cat.selected_count();
                for subject in cat.subjects.iter_mut() {
                    if let Some(slot) = subject.slots.iter().find(|s| s.item_ids() == item_ids) {
                        if !subject.selected_item_string.is_empty() {
                            return Some(lab_err("该实验项目已经选课"));
                        }
                        if already_selected >= cat.need_complete {
                            return Some(lab_err("该类实验已达到完成数量要求"));
                        }
                        if slot.is_ending {
                            return Some(lab_err("所选实验时间段已结束"));
                        }
                        if slot.not_begin {
                            return Some(lab_err("所选实验时间段尚未开始"));
                        }
                        if slot.is_full {
                            return Some(lab_err("所选实验时间段人数已满"));
                        }
                        if slot.is_conflict {
                            return Some(lab_err("所选时间段与其他实验课时间冲突"));
                        }
                        if slot.is_theory_conflict {
                            return Some(lab_err("所选时间段与理论课时间冲突"));
                        }
                        let summary = slot.summary_string();
                        subject.selected_item_string = summary;
                        subject.selected_slot_item_ids = Some(item_ids.to_string());
                        return Some(lab_ok(json!("实验时间组合选课成功（开发模拟源）")));
                    }
                }
            }
            Some(lab_err("未找到对应的实验时间组合"))
        }
        "schedule/ScheduleItemBySubject/stuDropCourseByGroup" => {
            let task_id = params.get("taskId").map(|s| s.as_str()).unwrap_or("");
            let group_id = params.get("groupId").map(|s| s.as_str()).unwrap_or("");
            let mut world = state.write().expect("mock state lock");
            let Some(course) = world.lab_courses.iter_mut().find(|c| c.id == task_id) else {
                return Some(lab_err("未找到对应的实验教学任务"));
            };
            let LabCourseMode::Groups(groups) = &mut course.mode else {
                return Some(lab_err("该课程不是整组选课模式"));
            };
            let Some(group) = groups.iter_mut().find(|g| g.id == group_id) else {
                return Some(lab_err("未找到对应的实验分组"));
            };
            if !group.has_select {
                return Some(lab_err("当前未选中该实验分组"));
            }
            group.has_select = false;
            group.select_count = (group.select_count - 1).max(0);
            Some(lab_ok(json!("整组退课成功（开发模拟源）")))
        }
        "schedule/ScheduleItemBySubject/stuDropCourse" => {
            let task_id = params.get("taskId").map(|s| s.as_str()).unwrap_or("");
            let subject_id = params.get("subjectId").map(|s| s.as_str()).unwrap_or("");
            let mut world = state.write().expect("mock state lock");
            let Some(course) = world.lab_courses.iter_mut().find(|c| c.id == task_id) else {
                return Some(lab_err("未找到对应的实验教学任务"));
            };
            let LabCourseMode::Subjects(cats) = &mut course.mode else {
                return Some(lab_err("该课程不是单项实验选课模式"));
            };
            for cat in cats.iter_mut() {
                if let Some(subject) = cat.subjects.iter_mut().find(|s| s.id == subject_id) {
                    if subject.selected_item_string.is_empty() {
                        return Some(lab_err("该实验项目尚未选课"));
                    }
                    subject.selected_item_string.clear();
                    subject.selected_slot_item_ids = None;
                    return Some(lab_ok(json!("实验退课成功（开发模拟源）")));
                }
            }
            Some(lab_err("未找到对应的实验项目"))
        }
        _ => None,
    }
}
