import { createBrowserRouter } from 'react-router'

import { ProtectedRoute } from '@/auth/ProtectedRoute'
import { AppLayout } from '@/components/AppLayout'
import { HomePage } from '@/pages/HomePage'
import { LoginPage } from '@/pages/LoginPage'
import { NotFoundPage } from '@/pages/NotFoundPage'
import { OfferingSyllabusPage } from '@/pages/OfferingSyllabusPage'
import { OfferingsPage } from '@/pages/OfferingsPage'
import { SyllabusReviewPage } from '@/pages/SyllabusReviewPage'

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
        ],
      },
    ],
  },
  { path: '*', element: <NotFoundPage /> },
])
