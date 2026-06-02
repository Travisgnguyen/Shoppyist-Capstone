library(dplyr)
library(readr)
library(ggplot2)

# =====================================================
#Read company scores
# =====================================================

scores2018 <- read_csv("2018_company_final_scores.csv")
scores2020 <- read_csv("2020_company_final_scores.csv")
scores2022 <- read_csv("2022_company_final_scores.csv")
scores2024 <- read_csv("2024_company_final_scores.csv")

scores2018$year <- 2018
scores2020$year <- 2020
scores2022$year <- 2022
scores2024$year <- 2024

# =====================================================
# COMBINE DATASETS
# =====================================================

all_scores <- bind_rows(
  scores2018,
  scores2020,
  scores2022,
  scores2024
)

all_scores <- all_scores %>%
  rename(company = Company)

# =====================================================
# CREATE LAG VARIABLES
# =====================================================

all_scores <- all_scores %>%
  arrange(company, year) %>%
  group_by(company) %>%
  mutate(
    
    abortion_prev = lag(abortion_score),
    gun_prev      = lag(gun_score),
    union_prev    = lag(union_score),
    env_prev      = lag(env_score),
    
    donations_prev = lag(total_donations),
    
    delta_abortion = abortion_score - abortion_prev,
    delta_gun      = gun_score - gun_prev,
    delta_union    = union_score - union_prev,
    delta_env      = env_score - env_prev
    
  ) %>%
  ungroup()

# =====================================================
# POLITICAL SPECTRUM SCORE
# =====================================================

all_scores <- all_scores %>%
  mutate(
    
    political_spectrum = (
      
      abortion_lean +
        gun_lean +
        union_lean +
        env_lean
      
    ) / 4
    
  )

# =====================================================
# VOLATILITY MEASURE
# =====================================================

all_scores <- all_scores %>%
  mutate(
    
    volatility = sqrt(
      
      delta_abortion^2 +
        delta_gun^2 +
        delta_union^2 +
        delta_env^2
      
    )
    
  )

# =====================================================
# REGRESSION SECTION
# KEEP ALL COMPANIES WITH USABLE OBSERVATIONS
# =====================================================

volatility_data <- all_scores %>%
  filter(
    
    !is.na(volatility),
    !is.na(abortion_prev),
    !is.na(gun_prev),
    !is.na(union_prev),
    !is.na(env_prev)
    
  )

volatility_model <- lm(
  
  volatility ~
    
    abortion_prev +
    gun_prev +
    union_prev +
    env_prev +
    donations_prev,
  
  data = volatility_data,
  
  na.action = na.exclude
  
)

summary(volatility_model)

# =====================================================
# HEATMAP SECTION
# ONLY COMPANIES WITH ALL 4 YEARS
# =====================================================

complete_companies <- all_scores %>%
  
  filter(!is.na(political_spectrum)) %>%
  
  group_by(company) %>%
  
  summarise(
    
    valid_years = n_distinct(year),
    
    .groups = "drop"
    
  ) %>%
  
  filter(valid_years == 4)

# =====================================================
# CLEAN HEATMAP DATA
# =====================================================

spectrum_clean <- all_scores %>%
  
  filter(
    company %in% complete_companies$company
  ) %>%
  
  filter(
    !is.na(political_spectrum)
  )

# =====================================================
# TOP 30 LARGEST IDEOLOGICAL SHIFTS
# =====================================================

most_changed <- spectrum_clean %>%
  
  group_by(company) %>%
  
  summarise(
    
    total_shift =
      
      max(
        political_spectrum,
        na.rm = TRUE
      ) -
      
      min(
        political_spectrum,
        na.rm = TRUE
      ),
    
    .groups = "drop"
    
  ) %>%
  
  arrange(
    desc(abs(total_shift))
  ) %>%
  
  slice(1:30)

# =====================================================
# FINAL HEATMAP DATA
# =====================================================

spectrum_heatmap <- spectrum_clean %>%
  
  inner_join(
    most_changed,
    by = "company"
  )

# =====================================================
# HEATMAP
# =====================================================

ggplot(
  
  spectrum_heatmap,
  
  aes(
    
    x = factor(year),
    
    y = reorder(
      company,
      total_shift
    ),
    
    fill = political_spectrum
    
  )
  
) +
  
  geom_tile(
    color = "white",
    linewidth = 0.2
  ) +
  
  scale_fill_gradient2(
    
    low = "#c77c7c",
    mid = "#cbb6e9",
    high = "#7da8c9",
    
    midpoint = 0,
    
    name = "Political\nSpectrum"
    
  ) +
  
  labs(
    
    title =
      "Political Spectrum Shifts Across Fortune 1000 Companies",
    
    subtitle =
      "Top 30 Companies with Largest Ideological Movement",
    
    x = "Election Cycle",
    
    y = "Company"
    
  ) +
  
  theme_minimal() +
  
  theme(
    
    axis.text.y = element_text(size = 25),
    
    axis.text.x = element_text(size = 25),
    
    axis.title.y = element_text(size = 28),
    
    axis.title.x = element_text(size = 28),
    
    plot.title = element_text(
      size = 30,
      face = "bold",
      hjust = 0
    ),
    
    plot.subtitle = element_text(
      size = 25,
      hjust = 0.5
    ),
    
    legend.title = element_text(size = 10),
    
    legend.text = element_text(size = 9)
    
  )

# =====================================================
# TOP 50 MOST VOLATILE COMPANIES
# =====================================================

most_volatile <- all_scores %>%
  
  group_by(company) %>%
  
  summarise(
    
    avg_volatility = mean(
      volatility,
      na.rm = TRUE
    ),
    
    .groups = "drop"
    
  ) %>%
  
  arrange(
    desc(avg_volatility)
  ) %>%
  
  slice(1:50)

volatile_heatmap <- all_scores %>%
  
  inner_join(
    most_volatile,
    by = "company"
  )