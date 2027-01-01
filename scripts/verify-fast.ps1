param(
    [ValidateSet("core", "ui", "scanner", "service", "diagnostics")]
    [string[]]$Suite = @("core"),
    [switch]$Detailed
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python)) { $Python = "python" }
$env:PYTHONPATH = Join-Path $Root "src"

$SuiteModules = @{
    core = @(
        "tests.test_engines",
        "tests.test_execution_control",
        "tests.test_formations",
        "tests.test_paths",
        "tests.test_alarm_skill_reader",
        "tests.test_skill_list_scan",
        "tests.test_skill_wheel_adapter",
        "tests.test_ending_skill_wheel",
        "tests.test_task_orchestrator",
        "tests.test_task_page_adapters",
        "tests.test_task_dynamic_adapters",
        "tests.test_task_dynamic_readers",
        "tests.test_task_page_classifier",
        "tests.test_task_page_source",
        "tests.test_task_screen_observer",
        "tests.test_task_viewport",
        "tests.test_task_startup",
        "tests.test_task_trainer_ability",
        "tests.test_task_modules",
        "tests.test_ongoing_training",
        "tests.test_training_preparation",
        "tests.test_window_resize"
    )
    ui = @(
        "tests.test_ui_smoke",
        "tests.test_skill_preset_ui",
        "tests.test_scroll_utils",
        "tests.test_data_and_service",
        "tests.test_settings_usage"
    )
    scanner = @(
        "tests.test_inventory_scanner",
        "tests.test_automatic_scan",
        "tests.test_current_configuration_scan",
        "tests.test_recognition",
        "tests.test_image_analysis",
        "tests.test_character_avatars",
        "tests.test_skill_ocr_pipeline",
        "tests.test_uma_navigation",
        "tests.test_vision_profile"
    )
    service = @(
        "tests.test_data_and_service",
        "tests.test_account_identification",
        "tests.test_automatic_scan",
        "tests.test_current_configuration_scan",
        "tests.test_diagnostics_replay",
        "tests.test_execution_control",
        "tests.test_task_runtime_service",
        "tests.test_settings_usage",
        "tests.test_devices_runtime_workflows"
    )
    diagnostics = @(
        "tests.test_diagnostics_replay",
        "tests.test_settings_usage"
    )
}

$SelectedModules = [System.Collections.Generic.List[string]]::new()
foreach ($Name in $Suite) {
    foreach ($Module in $SuiteModules[$Name]) {
        if (-not $SelectedModules.Contains($Module)) {
            [void]$SelectedModules.Add($Module)
        }
    }
}
if ($SelectedModules.Count -eq 0) { throw "未选择有效的测试范围" }

& $Python -m compileall -q src tests
if ($LASTEXITCODE) { throw "语法编译失败" }

$TestArguments = @("-X", "utf8", "-m", "unittest") + $SelectedModules.ToArray()
if ($Detailed) { $TestArguments += "-v" }
& $Python @TestArguments
if ($LASTEXITCODE) { throw "快速验证失败" }
