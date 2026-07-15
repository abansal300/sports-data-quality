select distinct on (source_game_id, source_player_id)
    id as raw_id,
    source_game_id,
    source_player_id,
    source_team,
    game_date,
    payload->>'player_name'      as player_name,
    (payload->>'min')::numeric   as min,
    (payload->>'pts')::int       as pts,
    (payload->>'reb')::int       as reb,
    (payload->>'ast')::int       as ast,
    (payload->>'fgm')::int       as fgm,
    (payload->>'fga')::int       as fga,
    ingested_at
from {{ source('raw', 'raw_player_game') }}
where source = 'espn'
order by source_game_id, source_player_id, ingested_at desc
