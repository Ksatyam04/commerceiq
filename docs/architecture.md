# CommerceIQ planned architecture

```mermaid
flowchart LR
    node0["Upload"]
    node1["Parse"]
    node2["Quality review"]
    node3["Publish version"]
    node4["Analytics"]
    node0 --> node1 --> node2 --> node3 --> node4
```

See the product specification for implementation milestones and verification criteria.
