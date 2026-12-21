import { useCallback, useRef, useState } from 'react'
import JobsList from './JobsList'
import JobDetail from './JobDetail'
import type { Job } from '../api'

/* Jobs & Review — one page (Piyush, 2026-12-21: Jobs and Review
   Studio were the same page twice). Jobs rail on the left, the
   Review Studio for the selected job on the right; phone stacks
   rail above studio and selecting a job scrolls to the studio.
   All job/clip behaviour lives in the two existing components —
   approval gate, trim, publish, reviewer unchanged. */
export default function JobsReview({ initialJobId, onGoPublish }: { initialJobId?: string; onGoPublish?: () => void }) {
  const [selectedId, setSelectedId] = useState<string | null>(initialJobId ?? null)
  const studioRef = useRef<HTMLDivElement>(null)

  const open = useCallback((job: Job) => {
    setSelectedId(job.id)
    // On stacked (phone) layouts bring the studio into view; on
    // desktop it is already beside the rail.
    if (window.innerWidth < 1280) {
      requestAnimationFrame(() =>
        studioRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }),
      )
    }
  }, [])

  // No job chosen yet: preselect the first job that needs review,
  // else the newest finished job, so the studio is never a dead end.
  const onJobs = useCallback((jobs: Job[]) => {
    setSelectedId((current) => {
      if (current && jobs.some((j) => j.id === current)) return current
      const pick =
        jobs.find((j) => j.status === 'awaiting_selection') ??
        jobs.find((j) => j.status === 'done') ??
        jobs[0]
      return pick?.id ?? null
    })
  }, [])

  return (
    <div className="grid items-start gap-5 xl:grid-cols-[330px_minmax(0,1fr)] 2xl:grid-cols-[370px_minmax(0,1fr)]">
      <div className="min-w-0 xl:sticky xl:top-24 xl:max-h-[calc(100vh-7rem)] xl:overflow-y-auto xl:pr-1">
        <JobsList compact selectedId={selectedId} onOpen={open} onJobs={onJobs} />
      </div>
      <div ref={studioRef} className="min-w-0 scroll-mt-24">
        {selectedId ? (
          <JobDetail
            key={selectedId}
            jobId={selectedId}
            embedded
            onBack={() => setSelectedId(null)}
            onOpenJob={open}
            onGoPublish={onGoPublish}
          />
        ) : (
          <div className="empty-state">
            Pick a job on the left — its clips open here in the Review
            Studio for approval.
          </div>
        )}
      </div>
    </div>
  )
}
