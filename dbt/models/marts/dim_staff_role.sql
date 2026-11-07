select
    role_id,
    role_name,
    is_direct_care
from {{ ref('stg_staff_roles') }}
