// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

/**
 * The clients page: the live client table and the Archived tab, kept apart
 * so PatientTable stays about live clients.
 */

import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { PatientTable } from "./PatientTable"
import { ArchivedPatients } from "./ArchivedPatients"

export function PatientsView() {
  const people = usePeopleTerm()
  return (
    <Tabs defaultValue="all" className="w-full">
      <TabsList>
        <TabsTrigger value="all">All {people.many}</TabsTrigger>
        <TabsTrigger value="archived">Archived</TabsTrigger>
      </TabsList>
      <TabsContent value="all">
        <PatientTable />
      </TabsContent>
      <TabsContent value="archived">
        <ArchivedPatients />
      </TabsContent>
    </Tabs>
  )
}
