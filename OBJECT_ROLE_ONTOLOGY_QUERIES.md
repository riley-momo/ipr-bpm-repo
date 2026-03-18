# Object Role Ontology Queries (Sections 5 & 6)

PREFIX ex: <http://www.example.com/>
PREFIX ocel: <https://stl.mie.utoronto.ca/ontologies/ocel/>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>

## Q1. Role inventory from aggregated OIG

```sparql
PREFIX ex: <http://www.example.com/>
PREFIX ocel: <https://stl.mie.utoronto.ca/ontologies/ocel/>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>

SELECT ?role ?activity ?otype
       ?partPop ?totalPop
  ?globalMin ?globalMax
  ?eventMin ?eventMax
  ?minCard ?maxCard
WHERE {
  ?role a ex:EventObjectRole ;
        ex:playsRoleIn ?activity ;
        ex:isRoleOf ?otype ;
        ex:participationPopulation ?partPop ;
        ex:totalPopulation ?totalPop ;
   ex:objectRoleMinCardinality ?globalMin ;
   ex:objectRoleMaxCardinality ?globalMax ;
   ex:eventRoleMinCardinality ?eventMin ;
   ex:eventRoleMaxCardinality ?eventMax ;
        ex:minCardinality ?minCard ;
        ex:maxCardinality ?maxCard .
}
ORDER BY ?activity ?otype
```

## Q2. Per-instance role constraints (Section 5.1: cardinality)

```sparql
PREFIX ex: <http://www.example.com/>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>

SELECT ?activity ?otype
  ?globalMin ?globalMax
  ?eventMin ?eventMax
  (IF(?globalMin = ?globalMax, "exact", "range") AS ?globalConstraintKind)
  (IF(?eventMin = ?eventMax, "exact", "range") AS ?eventConstraintKind)
  (IF(?eventMin = 1 && ?eventMax = 1, "exactly-one", "not-exactly-one") AS ?objectsPerEventSignal)
WHERE {
  ?role a ex:EventObjectRole ;
        ex:playsRoleIn ?activity ;
        ex:isRoleOf ?otype ;
   ex:objectRoleMinCardinality ?globalMin ;
   ex:objectRoleMaxCardinality ?globalMax ;
   ex:eventRoleMinCardinality ?eventMin ;
   ex:eventRoleMaxCardinality ?eventMax .
}
ORDER BY ?activity ?otype
```

## Q3. Global role behavior proxy (Section 5.1: reusability signal)

```sparql
PREFIX ex: <http://www.example.com/>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>

SELECT ?activity ?otype ?partPop ?totalPop ?globalMin ?globalMax ?eventMin ?eventMax
       (xsd:decimal(?partPop) / xsd:decimal(?totalPop) AS ?participationRatio)
  (IF(?globalMax <= 1, "single-use-like", "reusable-like") AS ?roleReuseSignal)
WHERE {
  ?role a ex:EventObjectRole ;
        ex:playsRoleIn ?activity ;
        ex:isRoleOf ?otype ;
        ex:participationPopulation ?partPop ;
        ex:totalPopulation ?totalPop ;
   ex:objectRoleMinCardinality ?globalMin ;
   ex:objectRoleMaxCardinality ?globalMax ;
   ex:eventRoleMinCardinality ?eventMin ;
   ex:eventRoleMaxCardinality ?eventMax .
  FILTER(?totalPop > 0)
}
ORDER BY ?activity ?otype
```

## Q4. Creation sub-role candidates (Section 5.1: trace-aware start role)

```sparql
PREFIX ex: <http://www.example.com/>
PREFIX ocel: <https://stl.mie.utoronto.ca/ontologies/ocel/>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>

SELECT ?activity ?otype ?partPop ?earliestPop
       (IF(?partPop = ?earliestPop, true, false) AS ?isCreationEquivalent)
WHERE {
  {
    SELECT ?activity ?otype ?partPop (COUNT(DISTINCT ?obj) AS ?earliestPop)
    WHERE {
      ?role a ex:EventObjectRole ;
            ex:playsRoleIn ?activity ;
            ex:isRoleOf ?otype ;
            ex:participationPopulation ?partPop .
      ?obj rdf:type ?otype ;
           ocel:earliestEvent ?ev .
      ?ev ocel:hasActivity ?activity .
    }
    GROUP BY ?activity ?otype ?partPop
  }
}
ORDER BY ?activity ?otype
```

## Q5. Closure sub-role candidates (Section 5.1: trace-aware end role)

```sparql
PREFIX ex: <http://www.example.com/>
PREFIX ocel: <https://stl.mie.utoronto.ca/ontologies/ocel/>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>

SELECT ?activity ?otype ?partPop ?latestPop
       (IF(?partPop = ?latestPop, true, false) AS ?isClosureEquivalent)
WHERE {
  {
    SELECT ?activity ?otype ?partPop (COUNT(DISTINCT ?obj) AS ?latestPop)
    WHERE {
      ?role a ex:EventObjectRole ;
            ex:playsRoleIn ?activity ;
            ex:isRoleOf ?otype ;
            ex:participationPopulation ?partPop .
      ?obj rdf:type ?otype ;
           ocel:latestEvent ?ev .
      ?ev ocel:hasActivity ?activity .
    }
    GROUP BY ?activity ?otype ?partPop
  }
}
ORDER BY ?activity ?otype
```

## Q6. Transformation candidates (Section 5.2: closure of one type + creation of another)

```sparql
PREFIX ex: <http://www.example.com/>
PREFIX ocel: <https://stl.mie.utoronto.ca/ontologies/ocel/>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>

SELECT ?activity ?sourceType ?targetType
       ?sourcePartPop ?sourceLatestPop
       ?targetPartPop ?targetEarliestPop
WHERE {
  {
    SELECT ?activity ?sourceType ?sourcePartPop (COUNT(DISTINCT ?srcObj) AS ?sourceLatestPop)
    WHERE {
      ?sourceRole a ex:EventObjectRole ;
                  ex:playsRoleIn ?activity ;
                  ex:isRoleOf ?sourceType ;
                  ex:participationPopulation ?sourcePartPop .
      ?srcObj rdf:type ?sourceType ;
              ocel:latestEvent ?srcLastEv .
      ?srcLastEv ocel:hasActivity ?activity .
    }
    GROUP BY ?activity ?sourceType ?sourcePartPop
  }
  {
    SELECT ?activity ?targetType ?targetPartPop (COUNT(DISTINCT ?tgtObj) AS ?targetEarliestPop)
    WHERE {
      ?targetRole a ex:EventObjectRole ;
                  ex:playsRoleIn ?activity ;
                  ex:isRoleOf ?targetType ;
                  ex:participationPopulation ?targetPartPop .
      ?tgtObj rdf:type ?targetType ;
              ocel:earliestEvent ?tgtFirstEv .
      ?tgtFirstEv ocel:hasActivity ?activity .
    }
    GROUP BY ?activity ?targetType ?targetPartPop
  }
  FILTER(?sourceType != ?targetType)
  FILTER(?sourcePartPop = ?sourceLatestPop)
  FILTER(?targetPartPop = ?targetEarliestPop)
}
ORDER BY ?activity ?sourceType ?targetType
```

## Q7. Top-down counterexamples for expected closure role (Section 6.2)

```sparql
PREFIX ex: <http://www.example.com/>
PREFIX ocel: <https://stl.mie.utoronto.ca/ontologies/ocel/>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>

SELECT DISTINCT ?obj ?actualLastActivity
WHERE {
  VALUES (?expectedActivity ?expectedType) {
    (ocel:Departure ex:otype_container)
  }

  ?obj rdf:type ?expectedType ;
       ocel:latestEvent ?lastEv .
  ?lastEv ocel:hasActivity ?actualLastActivity .

  FILTER(?actualLastActivity != ?expectedActivity)
}
ORDER BY ?obj
```

## Q8. Top-down counterexamples for expected creation role (Section 6.2)

```sparql
PREFIX ex: <http://www.example.com/>
PREFIX ocel: <https://stl.mie.utoronto.ca/ontologies/ocel/>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>

SELECT DISTINCT ?obj ?actualFirstActivity
WHERE {
  VALUES (?expectedActivity ?expectedType) {
    (ocel:Create_Order ex:otype_order)
  }

  ?obj rdf:type ?expectedType ;
       ocel:earliestEvent ?firstEv .
  ?firstEv ocel:hasActivity ?actualFirstActivity .

  FILTER(?actualFirstActivity != ?expectedActivity)
}
ORDER BY ?obj
```