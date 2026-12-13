export function taskResult(url?: string | null): string | undefined {
  if (!url?.startsWith('/') || url.startsWith('//')) return
  const path = url.split(/[?#]/)[0]
  const lesson = /^\/courses\/([a-zA-Z0-9_.-]+)\/lessons\/([a-zA-Z0-9_.-]+)\/outputs$/.exec(path)
  if (lesson) return '/plugin/processing?course_id=' + lesson[1] + '&lesson_id=' + lesson[2]
  const course = /^\/courses\/([a-zA-Z0-9_.-]+)$/.exec(path)
  if (course) return '/plugin/classroom?course_id=' + course[1]
  const routes = new Map([
    ['/downloads','/plugin/classroom?tab=downloads'], ['/courses','/plugin/classroom'],
    ['/classroom','/plugin/classroom'], ['/selection','/plugin/course_selection'],
    ['/selection/info','/plugin/course_selection'], ['/selection/catalog','/plugin/course_selection?tab=catalog'],
    ['/selection/auto','/plugin/course_selection?tab=auto'], ['/selection/captures','/plugin/course_selection?tab=captures'],
    ['/lab-selection','/plugin/lab_selection'], ['/settings','/settings'], ['/plugins','/plugins'], ['/accounts','/accounts'],
  ])
  return routes.get(path)
}
