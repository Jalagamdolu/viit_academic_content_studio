import { createBrowserRouter } from 'react-router'

import { ProtectedRoute } from '@/auth/ProtectedRoute'
import { AppLayout } from '@/components/AppLayout'
import { HomePage } from '@/pages/HomePage'
import { LoginPage } from '@/pages/LoginPage'
import { NotFoundPage } from '@/pages/NotFoundPage'
import { OfferingSyllabusPage } from '@/pages/OfferingSyllabusPage'
import { OfferingsPage } from '@/pages/OfferingsPage'
import { SyllabusReviewPage } from '@/pages/SyllabusReviewPage'
import { CoPoPage } from '@/pages/CoPoPage'
import { LessonPlanPage } from '@/pages/LessonPlanPage'
import { LessonPlansPage } from '@/pages/LessonPlansPage'
import { AdminJobsPage } from '@/pages/AdminJobsPage'
import { AdminTemplatesPage } from '@/pages/AdminTemplatesPage'
import { CourseFilePage } from '@/pages/CourseFilePage'
import { ResourcesPage } from '@/pages/ResourcesPage'
import { QuestionPaperPage, QuestionPapersPage } from '@/pages/QuestionPapersPage'
import { LectureMaterialPage, MaterialsPage } from '@/pages/MaterialsPage'

export const router = createBrowserRouter([
  { path: '/login', element: <LoginPage /> },
  {
    element: <ProtectedRoute />,
    children: [
      {
        element: <AppLayout />,
        children: [
          { path: '/', element: <HomePage /> },
          { path: '/offerings', element: <OfferingsPage /> },
          { path: '/offerings/:offeringId', element: <OfferingSyllabusPage /> },
          { path: '/syllabus/:versionId', element: <SyllabusReviewPage /> },
          { path: '/syllabus/:versionId/co-po', element: <CoPoPage /> },
          { path: '/syllabus/:versionId/resources', element: <ResourcesPage /> },
          { path: '/resource-lists/:listId', element: <ResourcesPage /> },
          { path: '/offerings/:offeringId/lesson-plans', element: <LessonPlansPage /> },
          { path: '/lesson-plans/:planId', element: <LessonPlanPage /> },
          { path: '/admin/jobs', element: <AdminJobsPage /> },
          { path: '/admin/templates', element: <AdminTemplatesPage /> },
          { path: '/offerings/:offeringId/course-file', element: <CourseFilePage /> },
          { path: '/offerings/:offeringId/question-papers', element: <QuestionPapersPage /> },
          { path: '/question-papers/:paperId', element: <QuestionPaperPage /> },
          { path: '/offerings/:offeringId/materials', element: <MaterialsPage /> },
          { path: '/lecture-materials/:materialId', element: <LectureMaterialPage /> },
        ],
      },
    ],
  },
  { path: '*', element: <NotFoundPage /> },
])
